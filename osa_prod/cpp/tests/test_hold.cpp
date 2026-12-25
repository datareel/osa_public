// SPDX-License-Identifier: GPL-3.0-or-later
// The TAM / FAM hold cores: hand-computed multi-day books on daily and 5-minute bars (entry, hold across days and a weekend,
// target, break-even stop, stop, time stop, max hold, FAM's weekly close), the money gate, persistence across
// days and restarts (book.json, the rebuild from steps.jsonl), the reload-each-cycle config rule, and the old OSA's
// plan book / bar files read as osa_prod reads them. Every number is worked out by hand in the comments.
//
// The two bugs the review found in the old OSA's TAM / FAM (equity unchanged day to day; PROD showing $10,000 and 0
// positions despite buys) are caught by: equity_moves_with_the_marks_every_day and
// positions_persist_across_days_and_restarts.
#include <fstream>
#include <cmath>
#include <algorithm>
#include <thread>
#include <chrono>

#include "broker_switches.h"
#include "hold_manager.h"
#include "manual_orders.h"
#include "sip_manager.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

cal::Date D(const char *s) {
  cal::Date d;
  cal::parse_date(s, d);
  return d;
}
Ts AT(const char *day, int hh, int mm) { return cal::from_et(D(day), hh * 60 + mm); }

// A plan in the old OSA's plan book shape (cpp/osa_hold hold_plans.h)
J plan_json(const std::string &id, const std::string &sym, const std::string &issued, double entry_high, double stop,
            std::vector<std::pair<double, double>> targets, const std::string &entry_by, const std::string &max_hold,
            const std::string &time_stop = "", std::vector<std::pair<double, double>> adds = {}, double score = 70) {
  J t = J::array(), a = J::array();
  for(auto &x : targets) t.push_back(J{{"label", "Sell"}, {"price", x.first}, {"part", x.second}, {"eta", nullptr}, {"hit", nullptr}});
  for(auto &x : adds) a.push_back(J{{"label", "Average down"}, {"price", x.first}, {"weight", x.second}, {"filled", nullptr}});
  return J{{"id", id},           {"model", "tam"},        {"product", sym},     {"issued", issued},     {"score", score},
           {"entry_low", entry_high * 0.98}, {"entry_high", entry_high}, {"entry_by", entry_by}, {"entry_weight", 0.5},
           {"adds", a},          {"stop", stop},          {"stop_rule", "low"}, {"targets", t},
           {"time_stop", time_stop.empty() ? J(nullptr) : J(time_stop)}, {"max_hold", max_hold}, {"breakeven_after", 1},
           {"status", "OPEN"},   {"closed", nullptr},     {"close_reason", ""}};
}

class MemSource : public HoldSource {
public:
  bool ok = true;
  std::vector<HoldPlan> list;
  std::map<std::string, std::map<std::string, Bar>> bars;
  std::vector<Split> split_list;
  bool splits(std::vector<Split> &out, std::string *) override {
    out = split_list;
    return true;
  }
  std::vector<Dividend> dividend_list;
  bool dividends(std::vector<Dividend> &out) override {
    out = dividend_list;
    return true;
  }
  void add(const J &p) {
    HoldPlan x;
    std::string why;
    if(!parse_hold_plan(p, x, &why)) std::cout << "bad test plan: " << why << "\n";
    for(auto &y : list)
      if(y.id == x.id) {
        y = x;
        return;
      }
    list.push_back(x);
  }
  void bar(const std::string &s, const char *day, double o, double h, double l, double c) {
    bars[s][day] = daily_bar(D(day), o, h, l, c, 100000);
  }
  bool plans(std::vector<HoldPlan> &out, std::string *why) override {
    if(!ok) {
      if(why) *why = "test: no plan book";
      return false;
    }
    out = list;
    return true;
  }
  bool bar(const std::string &s, const cal::Date &d, Bar &out) override {
    auto it = bars.find(s);
    if(it == bars.end() || !it->second.count(cal::iso(d))) return false;
    out = it->second.at(cal::iso(d));
    return true;
  }
  // 5-minute bars (the old OSA's market feed): symbol -> day -> bar start -> bar
  std::map<std::string, std::map<std::string, std::map<Ts, Bar>>> five;
  void bar5(const std::string &s, const char *day, int hh, int mm, double o, double h, double l, double c) {
    Ts t = cal::from_et(D(day), hh * 60 + mm);
    five[s][day][t] = Bar{t, px(o), px(h), px(l), px(c), 1000};
  }
  // every bar of the session at one price (then single bars are set over it)
  void flat5(const std::string &s, const char *day, double p) {
    for(int m = 570; m < cal::close_minute(D(day)); m += 5) bar5(s, day, m / 60, m % 60, p, p, p, p);
  }
  bool bars5(const std::string &s, const cal::Date &d, Ts until, std::vector<Bar> &out) override {
    out.clear();
    auto it = five.find(s);
    if(it == five.end() || !it->second.count(cal::iso(d))) return false;
    for(const auto &kv : it->second.at(cal::iso(d)))
      if(kv.first + 300 <= until) out.push_back(kv.second);
    return !out.empty();
  }
};

// A osa_prod data root with one hold core (the repo's core.json, renamed "h"), its manager and a memory source
// The days of these tests are laid out in the regular session
void regular_day(J &j) {
  j["hold"]["open_at"] = "09:40";   // the AI cores ship 09:30 (A487); the days of these tests are laid out from 09:40
  j["hold"].erase("extended_hours");        // ... and in the regular session (A488: a488_* turn it on)
  j["hold"]["close_delay_min"] = 40;
  if(j.contains("ai")) j["ai"].erase("hold_call_times");
}

struct World {
  std::string prod_root, osa = "/nonexistent";   // osa: the old OSA's data root
  MemSource src;
  std::unique_ptr<CoreHost> host;
  std::unique_ptr<HoldManager> mgr;
  World(const std::string &n, const std::string &repo_core, std::function<void(J &)> edit = nullptr) : prod_root(osa_test::scratch(n)) {
    J j;
    read_json(std::string(OSA_BUILD_REPO) + "/cores/" + repo_core + "/core.json", j);
    j["name"] = "h";
    regular_day(j);
    if(edit) edit(j);
    write(j);
    restart();
  }
  void write(const J &j) {
    fs::create_directories(prod_root + "/cores/h");
    std::ofstream(prod_root + "/cores/h/core.json") << j.dump(2);
  }
  // a new manager process: the book is loaded from disk
  void restart() {
    host = std::make_unique<CoreHost>(prod_root, false);
    mgr = std::make_unique<HoldManager>(*host, HoldManagerOptions{prod_root, osa, OSA_BUILD_REPO});
    mgr->set_source("h", &src);
  }
  // the morning and the evening cycle of a day
  void day(const char *d) {
    mgr->cycle(AT(d, 9, 45));
    mgr->cycle(AT(d, 16, 45));
  }
  const HoldCore &core() const { return *mgr->cores().at("h"); }
  const HoldBook &book() const { return core().book(); }
  Money equity() const { return book().equity(); }
  std::vector<std::string> fills() const {
    std::vector<std::string> v;
    for(const J &r : read_jsonl(prod_root + "/cores/h/hold/journal.jsonl"))
      if(r.value("type", "") == "fill")
        v.push_back(r["time"].get<std::string>().substr(0, 10) + " " + r["side"].get<std::string>() + " " +
                    std::to_string(r["qty"].get<long long>()) + "@" + J(r["price"].get<double>()).dump() + " " +
                    r["leg"].get<std::string>());
    return v;
  }
  std::vector<std::string> journal(const std::string &type) const {
    std::vector<std::string> v;
    for(const J &r : read_jsonl(prod_root + "/cores/h/hold/journal.jsonl"))
      if(r.value("type", "") == type) v.push_back(r.value("why", r.dump()));
    return v;
  }
};

const char *ISS = "2026-12-07T20:30:00-05:00";   // Monday evening's full run
const char *FAR = "2027-06-01T16:00:00-04:00";

// TAM: AAA, stop 45, targets 55 (1/3), 60 (1/2), 70 (the rest); bars 12/07-12/11
void aaa(MemSource &src) {
  src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{55.00, 1.0 / 3}, {60.00, 0.5}, {70.00, 1.0}},
                      "2026-12-11T16:00:00-05:00", FAR, "2026-12-31T16:00:00-05:00"));
  src.bar("AAA", "2026-12-07", 50.00, 50.80, 49.90, 50.50);
  src.bar("AAA", "2026-12-08", 50.80, 51.00, 49.80, 50.20);
  src.bar("AAA", "2026-12-09", 51.00, 53.00, 50.50, 52.00);
  src.bar("AAA", "2026-12-10", 53.00, 55.50, 52.80, 55.20);
  src.bar("AAA", "2026-12-11", 54.00, 54.50, 49.00, 49.50);
}
void aaa(World &w) { aaa(w.src); }

}  // namespace

// tam_public, $5,000 a plan, entry_weight 0.5. 12/08 morning: the last close (12/07) 50.50, so the limit is
// min(entry_high 50.00, 50.50 + 1% = 51.01) = 50.00 and the size 2,500 / 50.00 = 50 shares, with a DAY sell stop at 45.
//   12/08 low 49.80: BUY 50 @ min(open 50.80, 50.00) = 50.00. Cash 50,000 - 2,500 = 47,500.
//   12/09 targets: t1 round(50 / 3) = 17 @ 55.00, t2 round(33 / 2) = 17 @ 60.00, t3 the last 16 @ 70.00.
//   12/10 high 55.50: SELL 17 @ max(53.00, 55.00) = 55.00: proceeds 935, the cost of 17 = 2,500 x 17 / 50 = 850,
//         realized +85. 33 left, cost 1,650 (avg 50.00): the stop goes to 50.00 x 1.0005 = 50.025 -> 50.03.
//   12/11 low 49.00: the stop sells all 33 @ min(open 54.00, 50.03) = 50.03: 1,650.99 - 1,650 = +0.99.
// Realized 85.99; cash 47,500 + 935 + 1,650.99 = 50,085.99 = the equity; the position is closed "stop 50.03 hit".
TEST(golden_tam_entry_target_breakeven_stop) {
  World w("hold_g1", "tam_public");
  aaa(w);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"}) w.day(d);
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-10 SELL 17@55.0 t1", "2026-12-11 SELL 33@50.03 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(85.99));
  CHECK_EQ(w.book().state().cash, px(50085.99));
  CHECK_EQ(w.equity(), px(50085.99));
  CHECK_EQ(w.book().state().positions.size(), 0u);
  CHECK_EQ(w.book().state().closed.size(), 1u);
  CHECK_EQ(w.book().state().closed.back().reason, std::string("stop 50.03 hit"));
  std::vector<std::string> stops = w.journal("stop_level");
  CHECK_EQ(stops.size(), 1u);
}

// The same book: the equity is cash + shares x the day's close, every evening (the old OSA's TAM/FAM equity stayed the
// same day to day). 12/08: 47,500 + 50 x 50.20 = 50,010.00; 12/09: 47,500 + 50 x 52.00 = 50,100.00; 12/10: 48,435
// + 33 x 55.20 = 50,256.60. Each evening's equity record says the same.
TEST(equity_moves_with_the_marks_every_day) {
  World w("hold_eq", "tam_public");
  aaa(w);
  w.day("2026-12-08");
  CHECK_EQ(w.equity(), px(50010.00));
  w.day("2026-12-09");
  CHECK_EQ(w.equity(), px(50100.00));
  w.day("2026-12-10");
  CHECK_EQ(w.equity(), px(50256.60));
  std::vector<double> eq;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl"))
    if(r.value("type", "") == "equity") eq.push_back(r["equity"].get<double>());
  std::vector<double> want = {50010.00, 50100.00, 50256.60};
  CHECK(eq == want);
  J st;
  CHECK(read_json(w.prod_root + "/cores/h/hold/status.json", st));
  CHECK_EQ(st["equity"].get<double>(), 50256.60);
  CHECK_EQ(st["positions_open"].get<int>(), 1);
}

// The shares bought on 12/08 are in book.json that evening (50 shares, cash 47,500, not 50,000 and 0 positions);
// a new manager process each day loads them and goes on to the same result as one process (+85.99).
TEST(positions_persist_across_days_and_restarts) {
  World w("hold_persist", "tam_public");
  aaa(w);
  w.day("2026-12-08");
  J b;
  CHECK(read_json(w.prod_root + "/cores/h/hold/book.json", b));
  CHECK_EQ(b["positions"].size(), 1u);
  CHECK_EQ(b["positions"]["tam-AAA"]["shares"].get<long long>(), 50);
  CHECK_EQ(b["summary"]["cash"].get<double>(), 47500.0);
  CHECK_EQ(b["summary"]["positions_open"].get<int>(), 1);
  for(const char *d : {"2026-12-09", "2026-12-10", "2026-12-11"}) {
    w.restart();
    w.day(d);
    if(std::string(d) == "2026-12-09") CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 50);
  }
  CHECK_EQ(w.book().realized(), px(85.99));
  CHECK_EQ(w.equity(), px(50085.99));
}

// Time exits. BBB 20.00 (stop 18, target 25), time stop 12/10 16:00: no target sold by then, so the 12/10 evening
// step sells it at the 12/11 open 21.00: 125 shares (2,500 / 20) x +1.00 = +125.00. CCC 10.00 (stop 8, target 15),
// max hold 12/09 16:00: sold at the 12/10 open 10.50: 250 shares x +0.50 = +125.00. Realized +250.00; cash 50,250.
TEST(golden_tam_time_stop_and_max_hold) {
  World w("hold_g2", "tam_public");
  w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, {{25.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR,
                      "2026-12-10T16:00:00-05:00"));
  w.src.add(plan_json("tam-CCC", "CCC", ISS, 10.00, 8.00, {{15.00, 1.0}}, "2026-12-11T16:00:00-05:00",
                      "2026-12-09T16:00:00-05:00"));
  w.src.bar("BBB", "2026-12-07", 20.10, 20.20, 20.00, 20.10);
  w.src.bar("BBB", "2026-12-08", 20.50, 20.60, 19.90, 20.10);
  w.src.bar("BBB", "2026-12-09", 20.20, 20.50, 20.10, 20.40);
  w.src.bar("BBB", "2026-12-10", 20.50, 21.00, 20.40, 20.80);
  w.src.bar("BBB", "2026-12-11", 21.00, 21.20, 20.90, 21.10);
  w.src.bar("CCC", "2026-12-07", 10.10, 10.20, 10.00, 10.10);
  w.src.bar("CCC", "2026-12-08", 10.20, 10.30, 9.90, 10.20);
  w.src.bar("CCC", "2026-12-09", 10.30, 10.70, 10.20, 10.60);
  w.src.bar("CCC", "2026-12-10", 10.50, 10.60, 10.40, 10.50);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"}) w.day(d);
  std::vector<std::string> want = {"2026-12-08 BUY 125@20.0 e", "2026-12-08 BUY 250@10.0 e", "2026-12-10 SELL 250@10.5 x",
                                   "2026-12-11 SELL 125@21.0 x"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(250.00));
  CHECK_EQ(w.book().state().cash, px(50250.00));
  std::vector<std::string> exits = w.journal("exit");
  CHECK_EQ(exits.size(), 2u);
  CHECK(exits.size() == 2 && exits[0].rfind("max hold 2026-12-09", 0) == 0);
  CHECK(exits.size() == 2 && exits[1].rfind("time stop 2026-12-10", 0) == 0);
}

// The careful assumption on one daily bar: an entry that fills and a low under the stop the same day sell at the
// stop. 50 @ 50.00, the low 44.00 under the stop 45.00 -> 50 @ min(open 50.50, 45.00) = 45.00: -250.00.
// A gap under the stop the next day fills at the open: DDD 50 @ 50.00 on 12/08, 12/09 opens at 42.00 -> 50 @ 42.00:
// -400.00.
TEST(golden_tam_same_day_stop_and_gap) {
  World w("hold_g3", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.add(plan_json("tam-DDD", "DDD", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 44.00, 46.00);
  w.src.bar("DDD", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("DDD", "2026-12-08", 50.50, 51.00, 49.00, 49.50);
  w.src.bar("DDD", "2026-12-09", 42.00, 43.00, 41.00, 42.50);
  w.day("2026-12-08");
  w.day("2026-12-09");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-08 SELL 50@45.0 sl", "2026-12-08 BUY 50@50.0 e",
                                   "2026-12-09 SELL 50@42.0 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-650.00));
  CHECK_EQ(w.equity(), px(50000 - 650.00));
  // AAA is not adopted again after its stop (the plan id is in the closed list)
  CHECK_EQ(w.book().state().positions.size(), 0u);
}

// FFF's FAM plan: 100.00, stop 90.00, one average-down level at 95.00 (weight 0.25), Sell 1-3 at 150 / 200 / 250
J fff_plan() {
  J p = plan_json("fam-FFF", "FFF", "2026-12-07T21:30:00-05:00", 100.00, 90.00, {{150.00, 0.25}, {200.00, 1.0 / 3}, {250.00, 0.5}},
                  "2026-12-22T16:00:00-05:00", "2031-12-01T16:00:00-05:00", "", {{95.00, 0.25}});
  p["model"] = "fam";
  p["stop_rule"] = "weekly_close";
  p["breakeven_after"] = nullptr;
  return p;
}
void fff_bars(MemSource &src) {
  src.bar("FFF", "2026-12-07", 101.00, 102.00, 100.50, 101.00);
  src.bar("FFF", "2026-12-08", 100.50, 101.00, 99.50, 100.00);
  src.bar("FFF", "2026-12-09", 98.00, 98.50, 94.00, 95.50);
  src.bar("FFF", "2026-12-10", 94.00, 95.00, 89.00, 92.00);
  src.bar("FFF", "2026-12-11", 92.00, 92.50, 90.50, 91.00);
  src.bar("FFF", "2026-12-14", 90.50, 91.00, 89.00, 89.50);
  src.bar("FFF", "2026-12-15", 89.50, 90.00, 88.50, 89.00);
  src.bar("FFF", "2026-12-16", 89.00, 89.50, 88.50, 89.00);
  src.bar("FFF", "2026-12-17", 89.00, 89.50, 88.50, 89.00);
  src.bar("FFF", "2026-12-18", 89.00, 89.50, 87.50, 88.00);
  src.bar("FFF", "2026-12-21", 87.00, 88.00, 86.50, 87.50);
}

// FAM on the weekly-close stop (hold.stop_rule "plan", the plan's own FAM rule; fam_public, $10,000 a plan), averaging
// down (the owner 2026-12-15, the old OSA hold_trader.h day_orders): FFF 100.00, stop 90.00, one add at 95.00 (weight 0.25).
//   12/08 BUY 50 @ 100.00 (entry_weight 0.5 x 10,000 / 100). 12/09 morning: the last close 100.00, the add's limit
//   95.00 <= 100.00 + 1% (no chase), 0.25 x 10,000 / 95.00 = 26.3 -> 26 shares; the low 94.00 -> BUY 26 @ min(open
//   98.00, 95.00) = 95.00. Held 76, cost 5,000 + 2,470 = 7,470, cash 92,530.
//   12/10 low 89.00 is under the stop: the weekly-close rule does not look at lows, nothing sold.
//   Fri 12/11 close 91.00 >= 90: kept over the weekend (equity 92,530 + 76 x 91 = 99,446.00); Mon 12/14 close
//   89.50 (not a week's last day: 92,530 + 76 x 89.50 = 99,332.00). Fri 12/18 close 88.00 < 90: sold at Mon 12/21's
//   open 87.00: 76 x 87 = 6,612 - 7,470 = -858.00. Cash 92,530 + 6,612 = 99,142.00.
TEST(golden_fam_add_weekend_weekly_close_stop) {
  World w("hold_g4", "fam_public", [](J &j) { j["hold"]["stop_rule"] = "plan"; });
  w.src.add(fff_plan());
  fff_bars(w.src);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"}) w.day(d);
  CHECK_EQ(w.equity(), px(99446.00));
  w.mgr->cycle(AT("2026-12-12", 16, 45));   // Saturday: no step
  CHECK_EQ(w.book().state().steps, 12);   // start, open, close each day
  w.day("2026-12-14");
  CHECK_EQ(w.equity(), px(99332.00));
  for(const char *d : {"2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21"}) w.day(d);
  std::vector<std::string> want = {"2026-12-08 BUY 50@100.0 e", "2026-12-09 BUY 26@95.0 a1", "2026-12-21 SELL 76@87.0 x"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-858.00));
  CHECK_EQ(w.book().state().cash, px(99142.00));
  std::vector<std::string> exits = w.journal("exit");
  CHECK(exits.size() == 1 && exits[0] == "weekly close 88.00 under the stop 90.00");
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl"))   // no resting stop order on the weekly rule
    CHECK(!(r.value("type", "") == "order" && r.value("leg", "") == "sl"));
}

// FAM on its default, the wide disaster stop (owner 2026-12-15: "for FAM: keep a wide disaster stop"; fam_public
// disaster_stop_pct 30): a resting DAY sell stop 30 % under the last average-down level, 95.00 x 0.70 = 66.50, from
// the entry on; no weekly-close check. The same FFF book: 50 @ 100.00 on 12/08, the add 26 @ 95.00 on 12/09, held 76,
// cost 7,470, cash 92,530. The weekly closes under 90.00 (12/18: 88.00) sell nothing: 12/21 equity 92,530 + 76 x 87.50
// = 99,180.00. Tue 12/22 opens at 70.00 and trades down to 65.00 <= 66.50: the stop sells all 76 @ min(70.00, 66.50) =
// 66.50: 5,054.00 - 7,470 = -2,416.00; cash 92,530 + 5,054 = 97,584.00; closed "stop 66.50 hit".
TEST(golden_fam_average_down_disaster_stop) {
  World w("hold_g4d", "fam_public");
  w.src.add(fff_plan());
  fff_bars(w.src);
  w.src.bar("FFF", "2026-12-22", 70.00, 71.00, 65.00, 66.00);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15", "2026-12-16",
                       "2026-12-17", "2026-12-18", "2026-12-21"})
    w.day(d);
  CHECK(w.core().config().hold.stop_rule == "disaster" && w.core().config().hold.disaster_stop_pct == 30.0);
  CHECK(w.journal("exit").empty());
  CHECK_EQ(w.equity(), px(99180.00));
  CHECK_EQ(w.book().state().positions.at("fam-FFF").stop, px(66.50));
  w.day("2026-12-22");
  std::vector<std::string> want = {"2026-12-08 BUY 50@100.0 e", "2026-12-09 BUY 26@95.0 a1", "2026-12-22 SELL 76@66.5 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-2416.00));
  CHECK_EQ(w.book().state().cash, px(97584.00));
  CHECK(!w.book().state().closed.empty() && w.book().state().closed.back().reason == "stop 66.50 hit");
  std::vector<std::string> lv = w.journal("stop_level");
  CHECK(lv.size() == 1 && lv[0] == "stop_rule disaster");
}

// TAM averaging down (tam_public, $5,000 a plan; the owner 2026-12-15): AAA entry 50.00, average-down levels 48.00 and
// 46.00 (0.25 each), stop 45.00.
//   12/08 BUY 50 @ 50.00 (0.5 x 5,000 / 50.00); the day closes at 47.10.
//   12/09 morning, last 47.10: add 1 at 48.00 is over 47.10 + 1% = 47.57: not chased (no order, though the day's
//   high 48.50 would have filled it); add 2 at 46.00: 1,250 / 46.00 = 27.2 -> 27; the low 45.80 -> BUY 27 @ min(open
//   47.20, 46.00) = 46.00. The stop order covers 50 + 27 = 77 shares. Held 77, cost 2,500 + 1,242 = 3,742.
//   12/10 morning, last 46.50: add 1 still over 46.97: none. The low 44.50 <= 45.00: the stop sells 77 @ min(open
//   46.00, 45.00) = 45.00: 3,465 - 3,742 = -277.00; cash 50,000 - 277 = 49,723.00.
// average_down false: one entry of the full plan_dollars, 100 @ 50.00, no add order, the stop sells 100 @ 45.00: -500.00.
TEST(tam_average_down_leg_fills_no_chase) {
  auto setup = [](MemSource &src) {
    src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{55.00, 1.0 / 3}, {60.00, 0.5}, {70.00, 1.0}},
                      "2026-12-11T16:00:00-05:00", FAR, "", {{48.00, 0.25}, {46.00, 0.25}}));
    src.bar("AAA", "2026-12-07", 50.00, 50.80, 49.90, 50.50);
    src.bar("AAA", "2026-12-08", 50.50, 51.00, 47.00, 47.10);
    src.bar("AAA", "2026-12-09", 47.20, 48.50, 45.80, 46.50);
    src.bar("AAA", "2026-12-10", 46.00, 46.20, 44.50, 44.80);
  };
  World w("hold_tam_avgdown", "tam_public", [](J &j) { j["hold"]["stop_rule"] = "plan"; });   // the plan's stop 45.00
  setup(w.src);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10"}) w.day(d);
  CHECK(w.core().config().hold.average_down);
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 BUY 27@46.0 a2", "2026-12-10 SELL 77@45.0 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-277.00));
  CHECK_EQ(w.book().state().cash, px(49723.00));
  bool a1 = false;
  long long sl_qty = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl")) {
    if(r.value("type", "") != "order") continue;
    if(r.value("leg", "") == "a1") a1 = true;
    if(r.value("leg", "") == "sl" && r["time"].get<std::string>().substr(0, 10) == "2026-12-09") sl_qty = r["qty"].get<long long>();
  }
  CHECK(!a1);
  CHECK_EQ(sl_qty, 77);
  World one("hold_tam_one_entry", "tam_public", [](J &j) { j["hold"]["average_down"] = false; j["hold"]["stop_rule"] = "plan"; });
  setup(one.src);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10"}) one.day(d);
  std::vector<std::string> want1 = {"2026-12-08 BUY 100@50.0 e", "2026-12-10 SELL 100@45.0 sl"};
  CHECK(one.fills() == want1);
  CHECK_EQ(one.book().realized(), px(-500.00));
}

// Sell 1 ends averaging down (the old OSA: "Sell 1 filled: no more adds"): AAA 50 @ 50.00 on 12/08 (close 50.20); 12/09
// both adds are placed (48.00 and 46.00 <= 50.70; Sell 1 for round(50 / 3) = 17, sized on the morning's 50 shares) and
// the day trades 47.50 - 55.50: the add at 48.00 fills first (a bar's buys go first), 26 @ 48.00, then Sell 1 17 @
// 55.00, which cancels the add still working at 46.00; held 59. 12/10 morning: Sell 1 is filled, so no buy order,
// though the low 47.00 is under 48.00 again (the break-even stop sells the rest that day).
TEST(tam_sell_1_ends_averaging_down) {
  World w("hold_tam_s1", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{55.00, 1.0 / 3}, {60.00, 0.5}, {70.00, 1.0}},
                      "2026-12-11T16:00:00-05:00", FAR, "", {{48.00, 0.25}, {46.00, 0.25}}));
  w.src.bar("AAA", "2026-12-07", 50.00, 50.80, 49.90, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.80, 51.00, 49.80, 50.20);
  w.src.bar("AAA", "2026-12-09", 49.00, 55.50, 47.50, 54.00);
  w.src.bar("AAA", "2026-12-10", 48.50, 49.00, 47.00, 48.00);
  for(const char *d : {"2026-12-08", "2026-12-09"}) w.day(d);
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 BUY 26@48.0 a1", "2026-12-09 SELL 17@55.0 t1"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 59);
  std::vector<std::string> cancels = w.journal("cancel");
  CHECK(std::find(cancels.begin(), cancels.end(), "Sell 1 filled: no more averaging down") != cancels.end());
  // 12/10: the break-even stop (cost 3,748 / 76 = 49.32 x 1.0005 -> 49.35) sells the 59 at the open 48.50
  w.day("2026-12-10");
  want.push_back("2026-12-10 SELL 59@48.5 sl");
  CHECK(w.fills() == want);
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl"))
    if(r.value("type", "") == "order" && r["time"].get<std::string>().substr(0, 10) == "2026-12-10")
      CHECK(r.value("side", "") == "SELL");
}

// The stop rule is a per-core setting read at the next step (no restart). AAA: average-down levels 48.00 / 46.00,
// the plan's stop 45.00, held from 12/08. 12/09 the core switches to stop_rule "wider" with stop_wider_mult 2.0: the
// stop becomes 46.00 - 2.0 x (46.00 - 45.00) = 44.00 (TAM: add2 - 2 ATR for a plan written add2 - 1 ATR), journaled
// "stop_rule wider"; 12/09's low 44.50 no longer sells it (the plan's 45.00 would have). 12/10 "disaster" 10 %: 46.00
// x 0.90 = 41.40. The weekly-close rule never applies to TAM.
TEST(stop_rule_setting_applies_at_the_next_step) {
  World w("hold_stop_rule", "tam_public", [](J &j) { j["hold"]["stop_rule"] = "plan"; });   // starts on the plan's stop
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR, "",
                      {{48.00, 0.25}, {46.00, 0.25}}));
  w.src.bar("AAA", "2026-12-07", 50.00, 50.80, 49.90, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.80, 51.00, 49.80, 50.20);
  w.src.bar("AAA", "2026-12-09", 49.00, 49.20, 44.50, 47.00);
  w.src.bar("AAA", "2026-12-10", 47.00, 47.50, 46.50, 47.00);
  w.day("2026-12-08");
  CHECK_EQ(w.book().state().positions.at("tam-AAA").stop, px(45.00));
  J j;
  read_json(w.prod_root + "/cores/h/core.json", j);
  j["hold"]["stop_rule"] = "wider";
  j["hold"]["stop_wider_mult"] = 2.0;
  w.write(j);
  w.day("2026-12-09");
  CHECK_EQ(w.book().state().positions.at("tam-AAA").stop, px(44.00));
  CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 50 + 26 + 27);   // both levels bought, not stopped
  j["hold"]["stop_rule"] = "disaster";
  j["hold"]["disaster_stop_pct"] = 10;
  w.write(j);
  w.mgr->cycle(AT("2026-12-10", 9, 45));
  CHECK_EQ(w.book().state().positions.at("tam-AAA").stop, px(41.40));
  std::vector<std::string> lv = w.journal("stop_level");
  CHECK(lv.size() == 2 && lv[0] == "stop_rule wider" && lv[1] == "stop_rule disaster");
}

// The shipped TAM cores use the owner's 2026-12-15 pick: a resting stop 10 % under the last average-down level; the
// FAM cores 30 % (D59). With the AAA plan above (levels 48.00 / 46.00): 46.00 x 0.90 = 41.40.
TEST(shipped_tam_cores_use_the_10_pct_disaster_stop) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// The money gate: max_exposure 10,000, cash 4,000 after 6,000 held, 1,000 in working buys.
//   2,500: exposure 6,000 + 1,000 + 2,500 = 9,500 <= 10,000; cash 4,000 - 1,000 = 3,000 >= 2,500: goes.
//   3,500: exposure 10,500 > 10,000: refused (max_exposure).
//   cash 3,000 (a loss): 2,500 > 3,000 - 1,000 = 2,000: refused (cash).
TEST(hold_check_exposure_and_cash) {
  HoldSettings s;
  s.max_exposure = 10000;
  HoldState st;
  st.cash = px(4000);
  HoldPosition p;
  p.cost = px(6000);
  st.positions["x"] = p;
  CHECK_EQ(hold_check(s, st, px(1000), px(2500)), std::string());
  CHECK(hold_check(s, st, px(1000), px(3500)).rfind("max_exposure", 0) == 0);
  st.cash = px(3000);
  CHECK(hold_check(s, st, px(1000), px(2500)).rfind("cash", 0) == 0);
}

// max_open_plans 2: the older plans are adopted, the next one waits for a slot (A434, not skipped); a plan
// issued before start_day is neither adopted nor skipped; a plan for a ticker already held is skipped ("one entry
// per position", D20).
TEST(adoption_limits_and_start_day) {
  World w("hold_adopt", "tam_public", [](J &j) {
    j["hold"]["max_open_plans"] = 2;
    j["hold"]["start_day"] = "2026-12-07";
  });
  w.src.add(plan_json("tam-OLD", "OLD", "2026-12-04T20:30:00-05:00", 10.00, 9.00, {{12.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.add(plan_json("tam-A1", "AAA", "2026-12-07T03:00:00-05:00", 10.00, 9.00, {{12.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.add(plan_json("tam-A2", "AAA", "2026-12-07T20:30:00-05:00", 10.00, 9.00, {{12.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR, "", {}, 90));
  w.src.add(plan_json("tam-B", "BBB", "2026-12-07T20:30:00-05:00", 10.00, 9.00, {{12.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR, "", {}, 80));
  w.src.add(plan_json("tam-C", "CCC", "2026-12-07T20:30:00-05:00", 10.00, 9.00, {{12.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR, "", {}, 60));
  w.mgr->cycle(AT("2026-12-08", 9, 45));
  const HoldState &st = w.book().state();
  CHECK(st.positions.count("tam-A1") && st.positions.count("tam-B"));
  CHECK_EQ(st.positions.size(), 2u);
  CHECK_EQ(st.skipped.at("tam-A2"), std::string("the ticker is held by another plan"));
  CHECK(!w.book().mine("tam-C") && !st.skipped.count("tam-C"));
  CHECK_EQ(w.journal("wait").size(), 1u);
  CHECK(!st.skipped.count("tam-OLD") && !st.positions.count("tam-OLD"));
  // no bar for 12/07 yet: no last close, so no entry order (it waits for a price)
  CHECK_EQ(w.book().open_orders().size(), 0u);
}

// A core.json change is used by the next step, no restart: plan_dollars 5,000 -> 2,000 between 12/08's morning and
// 12/09's morning sizes 12/09's entry 1,000 / 20.00 = 50 shares (not 125); virtual_cash 50,000 -> 60,000 moves the
// cash by +10,000. A refused file (unknown key) keeps the last good config.
TEST(config_change_used_by_the_next_step) {
  World w("hold_cfg", "tam_public");
  w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, {{25.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("BBB", "2026-12-07", 21.00, 21.20, 20.90, 21.00);
  w.src.bar("BBB", "2026-12-08", 21.00, 21.20, 20.90, 21.00);   // over the 20.00 limit: no fill
  w.src.bar("BBB", "2026-12-09", 20.50, 20.60, 19.90, 20.10);
  w.day("2026-12-08");
  J j;
  read_json(w.prod_root + "/cores/h/core.json", j);
  j["hold"]["plan_dollars"] = 2000;
  j["hold"]["virtual_cash"] = 60000;
  w.write(j);
  w.day("2026-12-09");
  std::vector<std::string> want = {"2026-12-09 BUY 50@20.0 e"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().state().cash, px(60000 - 1000));
  CHECK_EQ(w.journal("config").size(), 1u);
  J bad = j;
  bad["hold"]["plan_dolars"] = 1;
  w.write(bad);
  w.mgr->cycle(AT("2026-12-10", 9, 45));
  CHECK_EQ(w.core().config().hold.plan_dollars, 2000.0);
}

// Disabled: no new plan is adopted and no buy placed, but the shares held keep their stop: AAA bought 12/08, the
// core is turned off, the 12/09 low 44.00 still sells it at the stop 45.00 (-250.00); EEE (issued 12/08) is not
// adopted.
TEST(disabled_core_keeps_its_exits) {
  World w("hold_off", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 49.00, 49.50);
  w.src.bar("AAA", "2026-12-09", 48.00, 48.50, 44.00, 44.50);
  w.day("2026-12-08");
  J j;
  read_json(w.prod_root + "/cores/h/core.json", j);
  j["enabled"] = false;
  w.write(j);
  w.src.add(plan_json("tam-EEE", "EEE", "2026-12-08T20:30:00-05:00", 10.00, 9.00, {{12.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("EEE", "2026-12-08", 10.00, 10.10, 9.90, 10.00);
  w.day("2026-12-09");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@45.0 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-250.00));
  CHECK(!w.book().mine("tam-EEE"));
  // with nothing left to look after, a disabled core makes no more steps
  long long steps = w.book().state().steps;
  w.day("2026-12-10");
  CHECK_EQ(w.book().state().steps, steps);
}

// The plan book: unreadable -> nothing is adopted and nothing is sold as "gone" (the stop still works); the model
// ending the plan (SOLD at 12/09 11:30) -> sold the next morning (A434: a day later before). AAA 50 @ 50.00 on 12/08;
// 12/09 the book is unreadable (kept); 12/10 the book says SOLD (closed 12/09 11:30) -> 12/10 open 47.50:
// 50 x -2.50 = -125.00.
TEST(plan_book_unreadable_or_ended) {
  World w("hold_book", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 49.00, 49.50);
  w.src.bar("AAA", "2026-12-09", 49.00, 49.50, 46.00, 47.50);
  w.src.bar("AAA", "2026-12-10", 47.50, 48.00, 46.50, 47.20);
  w.src.bar("AAA", "2026-12-11", 47.00, 47.50, 46.80, 47.10);
  w.day("2026-12-08");
  w.src.ok = false;
  w.day("2026-12-09");
  CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 50);
  CHECK(w.journal("exit").empty());
  w.src.ok = true;
  J p = plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR);
  p["status"] = "SOLD";
  p["closed"] = "2026-12-09T11:30:00-05:00";
  p["close_reason"] = "Event risk: sell now";
  w.src.add(p);
  w.day("2026-12-10");
  w.day("2026-12-11");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-10 SELL 50@47.5 x"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-125.00));
  std::vector<std::string> exits = w.journal("exit");
  CHECK(exits.size() == 1 && exits[0] == "the model ended the plan: Event risk: sell now");
}

// A434 (H6, KOD 12/2026): the model stops its plan on the plan's own stop 47.00, the core's rule is the 10% disaster
// stop under the last leg (46.00 x 0.9 = 41.40): the position is not sold, keeps 41.40, buys no average-down leg (46.00) any more, and still reaches its
// target. A step record without "rules" (made before A434) is rebuilt under the old rule: sold.
TEST(a434_a_plan_stopped_on_its_own_stop_keeps_the_disaster_stop) {
  World w("hold_h6", "tam_public");
  J p = plan_json("tam-AAA", "AAA", ISS, 50.00, 47.00, {{55.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR, "", {{46.00, 0.5}});
  w.src.add(p);
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 49.00, 49.50);
  w.src.bar("AAA", "2026-12-09", 49.00, 49.50, 46.50, 47.50);
  w.src.bar("AAA", "2026-12-10", 47.50, 48.00, 45.50, 47.20);   // through the leg's 46.00, over the 41.40 stop
  w.src.bar("AAA", "2026-12-11", 48.00, 55.50, 47.80, 55.20);
  w.day("2026-12-08");
  w.day("2026-12-09");
  p["status"] = "STOPPED";
  p["closed"] = "2026-12-09T15:30:00-05:00";
  p["close_reason"] = "Stop hit at 47.00";
  w.src.add(p);
  w.day("2026-12-10");
  CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 50);
  CHECK_EQ(w.book().state().positions.at("tam-AAA").stop, px(41.40));
  w.day("2026-12-11");
  std::vector<std::string> f = w.fills();
  CHECK_EQ(f.size(), 2u);
  CHECK(f.size() == 2 && f[0] == "2026-12-08 BUY 50@50.0 e" && f[1].rfind("2026-12-11 SELL 50@55.0", 0) == 0);
  CHECK(w.journal("exit").empty());
  // the same days as an older version recorded them: no "rules" in the step records
  std::string out;
  for(J r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")) {
    r.erase("rules");
    out += r.dump() + "\n";
  }
  std::ofstream(w.prod_root + "/cores/h/hold/steps.jsonl", std::ios::trunc) << out;
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-11", 17, 0));
  std::vector<std::string> exits = w.journal("exit");
  CHECK(!exits.empty() && exits[0] == "the model ended the plan: Stop hit at 47.00");
}

// A434: with one slot, BBB waits while AAA holds it, is bought the morning after AAA sold, and CCC, whose buy-by passed
// meanwhile, is never bought. DDD was skipped for good by an older version: it is offered the slot again.
TEST(a434_a_plan_waits_for_a_free_slot_until_its_buy_by) {
  World w("hold_slot", "tam_public", [](J &j) { j["hold"]["max_open_plans"] = 1; });
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{52.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR, "", {}, 90));
  w.src.add(plan_json("tam-CCC", "CCC", ISS, 10.00, 9.00, {{12.00, 1.0}}, "2026-12-08T16:00:00-05:00", FAR, "", {}, 85));
  w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, {{25.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR, "", {}, 80));
  for(const char *d : {"2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}) {
    w.src.bar("BBB", d, 20.00, 20.20, 19.90, 20.00);
    w.src.bar("CCC", d, 10.00, 10.10, 9.90, 10.00);
  }
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 49.00, 49.50);
  w.src.bar("AAA", "2026-12-09", 50.00, 52.50, 49.80, 52.20);
  w.day("2026-12-08");
  CHECK_EQ(w.journal("wait").size(), 2u);
  CHECK(w.book().state().skipped.empty());
  w.day("2026-12-09");
  w.day("2026-12-10");
  CHECK(w.book().state().positions.count("tam-BBB") && w.book().state().positions.at("tam-BBB").shares > 0);
  CHECK(!w.book().mine("tam-CCC"));
}

TEST(a434_an_old_slot_skip_is_offered_again) {
  World w("hold_oldskip", "tam_public", [](J &j) { j["hold"]["max_open_plans"] = 1; });
  w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, {{25.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("BBB", "2026-12-07", 20.00, 20.20, 19.90, 20.00);
  w.src.bar("BBB", "2026-12-08", 20.00, 20.20, 19.90, 20.00);
  w.src.ok = false;
  w.mgr->cycle(AT("2026-12-07", 9, 45));   // loads the core; the plan book is not read
  HoldBook b = w.book();
  b.state().skipped["tam-BBB"] = "10 plans open already";
  HoldPlan p = w.src.list[0];
  HoldStep s;
  s.now = AT("2026-12-08", 9, 45);
  s.enabled = s.plans_ok = true;
  HoldBook old = b;
  HoldRules rules("tam_rules", HoldRules::StopRule::DailyLow, true);
  rules.on_open(b, s, {p});
  CHECK(b.state().positions.count("tam-BBB") && !b.state().skipped.count("tam-BBB"));
  s.rules = 1;
  rules.on_open(old, s, {p});
  CHECK(!old.state().positions.count("tam-BBB"));
}

// The book is rebuilt from steps.jsonl when book.json is missing, broken or behind: the same book and the same
// journal as the live run (golden_tam_entry_target_breakeven_stop's three first days).
TEST(book_rebuilt_from_steps) {
  World w("hold_rebuild", "tam_public");
  aaa(w);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10"}) w.day(d);
  J live = w.book().to_json();
  std::string journal_live;
  read_text(w.prod_root + "/cores/h/hold/journal.jsonl", journal_live);
  std::string bookp = w.prod_root + "/cores/h/hold/book.json";
  // missing
  fs::remove(bookp);
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));   // after the day's steps: loads (rebuilds) only
  CHECK(w.book().to_json() == live);
  std::string journal_again;
  read_text(w.prod_root + "/cores/h/hold/journal.jsonl", journal_again);
  CHECK(journal_again == journal_live);
  // broken
  std::ofstream(bookp) << "{not json";
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK(w.book().to_json() == live);
  // behind (one step fewer than steps.jsonl)
  J old = live;
  old["steps"] = 5;
  old["cash"] = 1;
  std::ofstream(bookp) << old.dump();
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK_EQ(w.book().state().cash, px(48435.00));
  // and the next day goes on to the same end
  w.day("2026-12-11");
  CHECK_EQ(w.equity(), px(50085.99));
}

// The evening step waits for the day's bars (the old OSA's after-close run may be late) and runs at 20:00 with what
// is there: no fill, the orders cancelled, the mark kept.
TEST(evening_waits_for_the_bars) {
  World w("hold_wait", "tam_public");
  aaa(w);
  w.src.bars["AAA"].erase("2026-12-08");
  w.mgr->cycle(AT("2026-12-08", 9, 45));
  w.mgr->cycle(AT("2026-12-08", 16, 45));
  CHECK(!w.core().close_done(D("2026-12-08")));
  w.mgr->cycle(AT("2026-12-08", 20, 1));
  CHECK(w.core().close_done(D("2026-12-08")));
  CHECK(w.fills().empty());
  CHECK_EQ(w.equity(), px(50000));
}

// the old OSA's files as osa_prod reads them: a plan book entry in the old OSA's shape (ISO times with offsets, float prices),
// bars_latest.json "1d" rows, and the all_stocks CSV for a symbol bars_latest lacks.
TEST(osa_files_read_as_osa_reads_them) {
  std::string osa = osa_test::scratch("hold_osa_files");
  fs::create_directories(osa + "/cores/hold/tam/private_rules/screeners/tam/reports");
  fs::create_directories(osa + "/var/osa_hold/tam");
  fs::create_directories(osa + "/all_stocks/LLY");
  J book{{"active", J{{"tam-ADP-202610302030",
                       J{{"id", "tam-ADP-202610302030"}, {"model", "tam"}, {"product", "ADP"},
                         {"issued", "2026-10-30T20:30:02.491150-04:00"}, {"score", 72.6}, {"entry_low", 281.4073683731959},
                         {"entry_high", 286.0799865722656}, {"entry_by", "2026-11-05T16:00:00-05:00"}, {"entry_weight", 0.5},
                         {"adds", J::array({J{{"price", 276.42906799316404}, {"weight", 0.25}, {"filled", nullptr}}})},
                         {"stop", 258.7276553652905}, {"stop_rule", "low"},
                         {"targets", J::array({J{{"price", 299.7561521757532}, {"part", 0.3333333333333333}},
                                               J{{"price", 333.9465661844721}, {"part", 1.0}}})},
                         {"time_stop", "2026-12-01T16:00:00-05:00"}, {"max_hold", "2027-01-21T16:00:00-05:00"},
                         {"breakeven_after", 1}, {"status", "OPEN"}}}}},
         {"closed", J::array({J{{"id", "bad"}, {"product", "X"}}})}};
  std::ofstream(osa + "/cores/hold/tam/private_rules/screeners/tam/reports/tam_plans.json") << book.dump();
  std::ofstream(osa + "/var/osa_hold/tam/bars_latest.json")
      << J{{"1d", J{{"ADP", J::array({J::array({"2026-12-11", 300.5, 302.0, 299.0, 301.25, 1000000.0})})}}}}.dump();
  std::ofstream(osa + "/all_stocks/LLY/LLY_bars_20261211_030014.csv") << "Date,Time,Timezone,Open,High,Low,Close,Volume\n"
                                                                          "2026-12-10,00:00:00,,1,1,1,1,1\n";
  std::ofstream(osa + "/all_stocks/LLY/LLY_bars_20261214_030010.csv") << "Date,Time,Timezone,Open,High,Low,Close,Volume,SMA_50\n"
                                                                          "2026-12-11,00:00:00,,900.5,910,890.25,905.75,123456,880\n";
  OsaHoldSource src(osa, "tam", "private_rules");
  std::vector<HoldPlan> plans;
  std::string why;
  CHECK(src.plans(plans, &why));
  CHECK_EQ(plans.size(), 1u);   // the bad closed plan is skipped
  const HoldPlan &p = plans[0];
  CHECK_EQ(p.symbol, std::string("ADP"));
  CHECK_EQ(p.entry_high, px(286.08));   // 286.0799865... to 1/10000
  CHECK_EQ(p.stop, px(258.7277));
  CHECK_EQ(cal::et_iso(p.issued), std::string("2026-10-30T20:30:02"));
  CHECK_EQ(cal::et_iso(p.entry_by), std::string("2026-11-05T16:00:00"));
  CHECK_EQ(p.targets.size(), 2u);
  CHECK_EQ(p.adds.size(), 1u);
  CHECK(p.breakeven_after);
  CHECK(p.time_stop > 0);
  // the plan's JSON form reads back to the same plan
  HoldPlan q;
  CHECK(parse_hold_plan(hold_plan_json(p), q));
  CHECK(hold_plan_json(q) == hold_plan_json(p));
  Bar b;
  CHECK(src.bar("ADP", D("2026-12-11"), b));
  CHECK_EQ(b.c, px(301.25));
  CHECK_EQ(b.t, AT("2026-12-11", 9, 30));
  CHECK(!src.bar("ADP", D("2026-12-10"), b));
  CHECK(src.bar("LLY", D("2026-12-11"), b));   // the newest CSV
  CHECK_EQ(b.l, px(890.25));
  CHECK(!src.bar("LLY", D("2026-12-10"), b));  // only the newest file is read
  OsaHoldSource main(osa, "tam", "");
  CHECK(!main.plans(plans, &why));             // the main root has no plan book here
}

// The week's last trading day (FAM's weekly close): Friday, or Thursday before a Friday holiday (12/24/2026 is a
// Thursday, 12/25 a holiday)
TEST(last_trading_day_of_the_week) {
  CHECK(last_trading_day_of_week(D("2026-12-11")));
  CHECK(!last_trading_day_of_week(D("2026-12-10")));
  CHECK(last_trading_day_of_week(D("2026-12-24")));
  CHECK(!last_trading_day_of_week(D("2026-12-23")));
}

// The hold block is typed like the rest: unknown keys, a hold block on a SIP core, a settings block on a hold core,
// no hold block, out-of-range values are refused; the repo's four hold cores load.
TEST(hold_settings_refusals) {
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_public/core.json", j);
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(j, c, e));
  CHECK(c.model == ModelType::TamRules);
  CHECK_EQ(c.hold.plan_dollars, 5000.0);
  J a = j;
  a["hold"]["plan_dolars"] = 1;
  CHECK(!load_core_config(a, c, e));
  J b = j;
  b["settings"] = J{{"virtual_cash", 1000}};
  CHECK(!load_core_config(b, c, e));
  J d = j;
  d.erase("hold");
  CHECK(!load_core_config(d, c, e));
  J f = j;
  f["hold"]["max_open_plans"] = 0;
  CHECK(!load_core_config(f, c, e));
  J g = j;
  g["hold"]["start_day"] = "12/10/2026";
  CHECK(!load_core_config(g, c, e));
  J h = j;
  h["hold"]["plan_dollars"] = 60000;   // over max_exposure 50,000
  CHECK(!load_core_config(h, c, e));
  for(auto bad : {J{{"average_down", "yes"}}, J{{"stop_rule", "weekly"}}, J{{"stop_wider_mult", 0.5}}, J{{"stop_wider_mult", 6}},
                   J{{"disaster_stop_pct", 2}}, J{{"disaster_stop_pct", 70}}}) {
    J x = j;
    for(auto it = bad.begin(); it != bad.end(); ++it) x["hold"][it.key()] = it.value();
    CHECK(!load_core_config(x, c, e));
  }
  J ok = j;
  ok["hold"]["stop_rule"] = "";
  ok["hold"]["average_down"] = false;
  CHECK(load_core_config(ok, c, e) && c.hold.stop_rule.empty() && !c.hold.average_down);
  J s;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/private_rules/core.json", s);
  s["hold"] = j["hold"];
  CHECK(!load_core_config(s, c, e));
  for(const char *n : {"tam_public", "tam_private", "fam_public", "fam_private"}) {
    CoreConfig x;
    CHECK(load_core_file(std::string(OSA_BUILD_REPO) + "/cores/" + n + "/core.json", x, e));
    CHECK(is_hold_model(x.model));
  }
}

// The osa_prod manager runs the hold cores' steps (one core.json read per cycle) and never starts a SIP day for them.
TEST(sip_manager_runs_the_hold_steps) {
  std::string prod_root = osa_test::scratch("hold_sipmgr"), osa = osa_test::scratch("hold_sipmgr_osa");
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_public/core.json", j);
  fs::create_directories(prod_root + "/cores/tam_public");
  std::ofstream(prod_root + "/cores/tam_public/core.json") << j.dump(2);
  ManagerOptions o;
  o.prod_data = prod_root;
  o.osa_data = osa;
  o.repo = OSA_BUILD_REPO;
  o.run_jobs = false;
  SipManager m(o);
  MemSource src;
  aaa(src);
  m.hold().set_source("tam_public", &src);
  m.cycle(AT("2026-12-08", 9, 45));
  m.cycle(AT("2026-12-08", 16, 45));
  CHECK(m.days().empty());   // no SIP day for a hold core
  J st = m.status(AT("2026-12-08", 16, 45));
  CHECK_EQ(st["hold"]["tam_public"]["positions_open"].get<int>(), 1);
  CHECK_EQ(st["hold"]["tam_public"]["equity"].get<double>(), 50010.0);
}

// A manual sell of a hold position (osa_manual_trade): written after the 12/08 evening step, taken by the next
// manager cycle, recorded in steps.jsonl; the 12/09 morning sells all 50 at the open 51.00 (+50.00) and no stop or
// target is placed for it; the plan is closed, so it is not adopted again. A part sale is refused, and so is a buy
// (tam_public takes no manual buys: hold.manual_buys false).
// A rebuild from steps.jsonl gives the same book.
TEST(manual_sell_of_a_hold_position) {
  World w("hold_manual", "tam_public");
  aaa(w);
  w.day("2026-12-08");
  auto request = [&](const std::string &id, J extra) {
    J q{{"schema", "manual_order/1"}, {"id", id}, {"core", "h"}, {"created", "2026-12-08T17:00:00"}, {"symbol", "AAA"}};
    for(auto it = extra.begin(); it != extra.end(); ++it) q[it.key()] = it.value();
    atomic_write(w.prod_root + "/cores/h/manual/requests/" + id + ".json", q.dump());
  };
  request("20261208T170000-0001", J{{"action", "sell"}, {"shares", 10}});
  request("20261208T170001-0002", J{{"action", "buy"}, {"shares", 10}, {"stop", 40.0}});
  request("20261208T170002-0003", J{{"action", "sell"}});
  w.mgr->cycle(AT("2026-12-08", 17, 5));
  J a, b, c;
  CHECK(read_json(w.prod_root + "/cores/h/manual/done/20261208T170000-0001.json", a));
  CHECK(read_json(w.prod_root + "/cores/h/manual/done/20261208T170001-0002.json", b));
  CHECK(read_json(w.prod_root + "/cores/h/manual/done/20261208T170002-0003.json", c));
  CHECK_EQ(a["result"].value("status", ""), std::string("refused"));
  CHECK_EQ(b["result"].value("status", ""), std::string("refused"));
  CHECK_EQ(c["result"].value("status", ""), std::string("placed"));
  w.day("2026-12-09");
  w.day("2026-12-10");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@51.0 x"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().state().positions.size(), 0u);
  CHECK_EQ(w.book().realized(), px(50.0));
  CHECK(w.book().open_orders().empty());
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK(w.book().to_json() == live);
}

// A260: a flatten that names a ticker flattens that ticker only: a flatten of ZZZ (not held) is refused and AAA is
// kept; a flatten of AAA sells it at the next open. Before, any flatten sold every hold position.
TEST(a260_hold_flatten_one_ticker) {
  World w("hold_flat_one", "tam_public");
  aaa(w);
  w.day("2026-12-08");
  auto request = [&](const std::string &id, const std::string &sym) {
    J q{{"schema", "manual_order/1"}, {"id", id}, {"core", "h"}, {"created", "2026-12-08T17:00:00"}, {"symbol", sym}, {"action", "flatten"}};
    atomic_write(w.prod_root + "/cores/h/manual/requests/" + id + ".json", q.dump());
  };
  request("20261208T170000-0001", "ZZZ");
  w.mgr->cycle(AT("2026-12-08", 17, 5));
  J a;
  CHECK(read_json(w.prod_root + "/cores/h/manual/done/20261208T170000-0001.json", a));
  CHECK_EQ(a["result"].value("status", ""), std::string("refused"));
  CHECK_EQ(w.book().state().positions.size(), 1u);
  request("20261208T170100-0002", "AAA");
  w.mgr->cycle(AT("2026-12-08", 17, 6));
  J b;
  CHECK(read_json(w.prod_root + "/cores/h/manual/done/20261208T170100-0002.json", b));
  CHECK_EQ(b["result"].value("status", ""), std::string("placed"));
  w.day("2026-12-09");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@51.0 x"};
  CHECK(w.fills() == want);
}

// ---- the owner's manual buy tickets (the old OSA osa_hold_manual.py; CHANGELOG A59) ----

namespace {
// A manual_order/1 request file for core "h", written at `created` (US Eastern, no zone)
void hold_request(World &w, const std::string &id, const std::string &created, J extra) {
  J q{{"schema", "manual_order/1"}, {"id", id}, {"core", "h"}, {"created", created}};
  for(auto it = extra.begin(); it != extra.end(); ++it) q[it.key()] = it.value();
  atomic_write(w.prod_root + "/cores/h/manual/requests/" + id + ".json", q.dump());
}
J hold_answer(World &w, const std::string &id) {
  J a;
  read_json(w.prod_root + "/cores/h/manual/done/" + id + ".json", a);
  return a.contains("result") ? a["result"] : J::object();
}
// the journal's records of one type and leg ("" = any leg)
std::vector<J> hold_records(World &w, const std::string &type, const std::string &leg = "") {
  std::vector<J> v;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl"))
    if(r.value("type", "") == type && (leg.empty() || r.value("leg", "") == leg)) v.push_back(r);
  return v;
}
void allow_manual(J &j) { j["hold"]["manual_buys"] = true; }
const std::string *manual_id(const HoldBook &b, const std::string &sym) {
  for(const auto &kv : b.state().positions)
    if(kv.second.plan.symbol == sym && kv.second.plan.manual) return &kv.first;
  return nullptr;
}
}  // namespace

// A ticket written Monday 12/07 after the evening step: buy 100 MMM at 19.00, stop 17.00, target 25.00, 3 days
// (buy by Thursday 12/10 16:00). It waits in the book's tickets until the next morning step, which adopts it like a
// plan (a waiting manual position). Each morning a DAY limit: min(19.00, the last close + 1%) = 19.00 for 100 shares
// (its own size, not plan_dollars), with the TAM DAY stop 17.00:
//   12/08 low 19.50: no fill; the evening cancels the DAY orders and the ticket keeps waiting
//   12/09 low 18.50: BUY 100 @ min(open 19.60, 19.00) = 19.00; cash 50,000 - 1,900 = 48,100
//   12/10: held; the stop 17.00 and the target 25.00 work as for any plan
// The rebuild from steps.jsonl gives the same book.
TEST(manual_buy_ticket_adopted_next_morning_and_replaced_until_filled) {
  World w("hold_mbuy", "tam_public", allow_manual);
  w.src.bar("MMM", "2026-12-07", 20.00, 20.20, 19.80, 20.00);
  w.src.bar("MMM", "2026-12-08", 20.00, 20.50, 19.50, 19.80);
  w.src.bar("MMM", "2026-12-09", 19.60, 19.90, 18.50, 19.20);
  w.src.bar("MMM", "2026-12-10", 19.30, 20.00, 19.00, 19.90);
  w.day("2026-12-07");
  hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00",
               J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 100}, {"limit", 19.0}, {"stop", 17.0}, {"target", 25.0}, {"days", 3}});
  w.mgr->cycle(AT("2026-12-07", 17, 5));
  J a = hold_answer(w, "20261207T170000-0001");
  CHECK_EQ(a.value("status", ""), std::string("placed"));
  CHECK(a.value("reason", "").find("by 2026-12-10") != std::string::npos);
  CHECK_EQ(w.book().state().tickets.size(), 1u);
  CHECK(w.book().state().positions.empty());   // not adopted until the next morning step
  const HoldPlan &t = w.book().state().tickets.begin()->second;
  CHECK(t.manual && t.shares == 100 && t.entry_high == px(19.0) && t.stop == px(17.0) && t.targets.size() == 1u);
  CHECK_EQ(t.entry_by, cal::from_et(D("2026-12-10"), 960));
  w.day("2026-12-08");
  CHECK(w.book().state().tickets.empty());
  const std::string *id = manual_id(w.book(), "MMM");
  CHECK(id != nullptr);
  if(!id) return;
  CHECK(!w.book().state().positions.at(*id).open);
  w.day("2026-12-09");
  w.day("2026-12-10");
  std::vector<std::string> want = {"2026-12-09 BUY 100@19.0 e"};
  CHECK(w.fills() == want);
  std::vector<J> e = hold_records(w, "order", "e");
  CHECK_EQ(e.size(), 2u);   // 12/08 and 12/09, the same DAY limit each day
  for(const J &o : e) CHECK(o["qty"].get<long long>() == 100 && o["limit"].get<double>() == 19.0);
  CHECK_EQ(hold_records(w, "order", "sl").size(), 3u);   // the TAM stop: 12/08, 12/09 (with the entry), 12/10
  CHECK_EQ(hold_records(w, "order", "t1").size(), 1u);   // 12/10: the target 25.00
  CHECK_EQ(w.book().state().positions.at(*id).shares, 100);
  CHECK_EQ(w.book().state().cash, px(48100.0));
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK(w.book().to_json() == live);
}

// A485: the owner's controls on a hold core. Paused on 12/07 and still paused after a restart: AAA's plan is not bought on
// 12/08; at half size it is bought on 12/09 with 25 of 50 shares; the owner's stop 48.00 replaces 45.00 and sells on 12/10.
TEST(a485_owner_controls_of_a_hold_core) {
  World w("hold_owner", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", "2026-12-07T20:30:00-05:00", 50.00, 45.00, {{60.00, 1.0}}, "2026-12-14T16:00:00-05:00", FAR));
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.20, 50.40, 49.50, 50.10);
  w.src.bar("AAA", "2026-12-09", 50.10, 50.40, 49.50, 50.00);
  w.src.bar("AAA", "2026-12-10", 49.50, 49.80, 47.50, 47.60);
  hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", J{{"action", "pause"}});
  hold_request(w, "20261207T170001-0002", "2026-12-07T17:00:01", J{{"action", "pause"}, {"session", "pre"}});
  w.mgr->cycle(AT("2026-12-07", 17, 5));
  CHECK_EQ(hold_answer(w, "20261207T170000-0001").value("status", ""), std::string("done"));
  CHECK_EQ(hold_answer(w, "20261207T170001-0002").value("status", ""), std::string("refused"));
  w.restart();
  w.day("2026-12-08");
  CHECK(w.fills().empty());
  CHECK(!read_owner_controls(w.prod_root + "/cores/h", "2026-12-08").none());
  hold_request(w, "20261208T170000-0003", "2026-12-08T17:00:00", J{{"action", "resume"}});
  hold_request(w, "20261208T170001-0004", "2026-12-08T17:00:01", J{{"action", "size"}, {"symbol", "AAA"}, {"part", 0.5}});
  w.mgr->cycle(AT("2026-12-08", 17, 5));
  w.day("2026-12-09");
  CHECK(w.fills() == std::vector<std::string>{"2026-12-09 BUY 25@50.0 e"});
  hold_request(w, "20261209T170000-0005", "2026-12-09T17:00:00", J{{"action", "levels"}, {"symbol", "AAA"}, {"stop", 48.0}});
  hold_request(w, "20261209T170001-0006", "2026-12-09T17:00:01", J{{"action", "levels"}, {"symbol", "AAA"}, {"stop", 55.0}});
  hold_request(w, "20261209T170002-0007", "2026-12-09T17:00:02", J{{"action", "levels"}, {"symbol", "ZZZ"}, {"stop", 48.0}});
  w.mgr->cycle(AT("2026-12-09", 17, 5));
  CHECK_EQ(hold_answer(w, "20261209T170000-0005").value("status", ""), std::string("done"));
  CHECK_EQ(hold_answer(w, "20261209T170001-0006").value("status", ""), std::string("refused"));
  CHECK_EQ(hold_answer(w, "20261209T170002-0007").value("status", ""), std::string("refused"));
  w.day("2026-12-10");
  CHECK(w.fills() == std::vector<std::string>({"2026-12-09 BUY 25@50.0 e", "2026-12-10 SELL 25@48.0 sl"}));
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK(w.book().to_json() == live);
}

// A ticket for 2 days (buy by Wednesday 12/09) that never fills: a DAY limit 12/08 and 12/09, then the 12/09 evening
// step retires it ("buy-by passed"); 12/10 places nothing. A ticket the core cannot adopt before its buy-by (the core
// disabled) leaves the tickets at the first morning after it.
TEST(manual_buy_ticket_expires_after_its_days) {
  World w("hold_mexp", "tam_public", allow_manual);
  for(const char *d : {"2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}) w.src.bar("MMM", d, 20.00, 20.50, 19.50, 20.00);
  w.day("2026-12-07");
  hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00",
               J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 100}, {"limit", 19.0}, {"days", 2}});
  w.mgr->cycle(AT("2026-12-07", 17, 5));
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10"}) w.day(d);
  CHECK(w.fills().empty());
  CHECK_EQ(hold_records(w, "order", "e").size(), 2u);
  CHECK(w.book().state().positions.empty());
  CHECK(w.book().state().tickets.empty());
  CHECK(!w.book().state().closed.empty() && w.book().state().closed.back().reason == "buy-by passed");

  World x("hold_mexp2", "tam_public", [](J &j) { allow_manual(j); j["enabled"] = false; });
  x.src.bar("MMM", "2026-12-07", 20.00, 20.50, 19.50, 20.00);
  x.mgr->cycle(AT("2026-12-07", 17, 0));
  hold_request(x, "20261207T170000-0001", "2026-12-07T17:00:00",
               J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 10}, {"limit", 19.0}, {"days", 1}});
  x.mgr->cycle(AT("2026-12-07", 17, 5));
  CHECK_EQ(x.book().state().tickets.size(), 1u);
  // a disabled core makes no step with nothing held: the core is enabled again for 12/09 (after the 12/08 buy-by)
  J j;
  read_json(x.prod_root + "/cores/h/core.json", j);
  j["enabled"] = true;
  x.write(j);
  x.day("2026-12-09");
  CHECK(x.book().state().tickets.empty());
  CHECK(x.book().state().positions.empty());
  CHECK_EQ(hold_records(x, "ticket").size(), 1u);
}

// No stop and no target = buy and hold: after the fill no sell order is ever placed (no stop, no target), a fall far
// under the buy sells nothing, and only a manual sell sells it (all of it, at the next open). A part sale is refused.
TEST(manual_buy_and_hold_has_no_stop_or_target) {
  World w("hold_mhold", "fam_public", allow_manual);
  w.src.bar("MMM", "2026-12-07", 20.00, 20.20, 19.80, 20.00);
  w.src.bar("MMM", "2026-12-08", 19.50, 19.90, 18.80, 19.00);
  w.src.bar("MMM", "2026-12-09", 15.00, 15.50, 12.00, 12.50);
  w.src.bar("MMM", "2026-12-10", 12.40, 12.80, 11.00, 11.50);
  w.src.bar("MMM", "2026-12-11", 11.00, 11.50, 10.00, 10.50);
  w.src.bar("MMM", "2026-12-14", 10.20, 10.80, 10.00, 10.40);
  w.day("2026-12-07");
  hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00",
               J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 50}, {"limit", 19.5}, {"stop", nullptr}, {"target", nullptr}});
  w.mgr->cycle(AT("2026-12-07", 17, 5));
  J a = hold_answer(w, "20261207T170000-0001");
  CHECK_EQ(a.value("status", ""), std::string("placed"));
  CHECK(a.value("reason", "").find("buy and hold") != std::string::npos);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"}) w.day(d);
  std::vector<std::string> want = {"2026-12-08 BUY 50@19.5 e"};
  CHECK(w.fills() == want);
  const std::string *id = manual_id(w.book(), "MMM");
  CHECK(id != nullptr);
  if(!id) return;
  const HoldPosition &p = w.book().state().positions.at(*id);
  CHECK(p.plan.stop == 0 && p.plan.targets.empty() && p.stop == 0 && p.shares == 50 && p.exiting.empty());
  int sells = 0;
  for(const J &o : hold_records(w, "order")) sells += o.value("side", "") == "SELL";
  CHECK_EQ(sells, 0);
  hold_request(w, "20261211T170000-0002", "2026-12-11T17:00:00", J{{"action", "sell"}, {"symbol", "MMM"}, {"shares", 20}});
  hold_request(w, "20261211T170001-0003", "2026-12-11T17:00:01", J{{"action", "sell"}, {"symbol", "MMM"}});
  w.mgr->cycle(AT("2026-12-11", 17, 5));
  CHECK_EQ(hold_answer(w, "20261211T170000-0002").value("status", ""), std::string("refused"));
  CHECK_EQ(hold_answer(w, "20261211T170001-0003").value("status", ""), std::string("placed"));
  w.day("2026-12-14");
  want.push_back("2026-12-14 SELL 50@10.2 x");
  CHECK(w.fills() == want);
  CHECK(w.book().state().positions.empty());
}

// The money gate still applies. At the request: 3,000 x 19.00 = 57,000 over the 50,000 cash is refused (max_exposure
// raised to 100,000 so the cash is the limit). At the DAY order: two tickets that each fit (MMM 2,000 x 19.00 =
// 38,000; NNN 1,000 x 15.00 = 15,000) do not fit together: the 12/08 morning places MMM's buy, and NNN's is refused
// (cash 50,000 - working 38,000 = 12,000 under 15,000), journaled.
TEST(manual_buy_account_checks) {
  World w("hold_mcash", "tam_public", [](J &j) { allow_manual(j); j["hold"]["max_exposure"] = 100000; });
  w.src.bar("MMM", "2026-12-07", 20.00, 20.20, 19.80, 20.00);
  w.src.bar("NNN", "2026-12-07", 15.50, 15.80, 15.20, 15.50);
  w.src.bar("MMM", "2026-12-08", 20.00, 20.50, 19.50, 19.80);
  w.src.bar("NNN", "2026-12-08", 15.50, 15.80, 15.20, 15.50);
  w.day("2026-12-07");
  hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 3000}, {"limit", 19.0}});
  hold_request(w, "20261207T170001-0002", "2026-12-07T17:00:01", J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 2000}, {"limit", 19.0}});
  hold_request(w, "20261207T170002-0003", "2026-12-07T17:00:02", J{{"action", "buy"}, {"symbol", "NNN"}, {"shares", 1000}, {"limit", 15.0}});
  w.mgr->cycle(AT("2026-12-07", 17, 5));
  J a = hold_answer(w, "20261207T170000-0001");
  CHECK_EQ(a.value("status", ""), std::string("refused"));
  CHECK(a.value("reason", "").find("cash") == 0);
  CHECK_EQ(hold_answer(w, "20261207T170001-0002").value("status", ""), std::string("placed"));
  CHECK_EQ(hold_answer(w, "20261207T170002-0003").value("status", ""), std::string("placed"));
  w.mgr->cycle(AT("2026-12-08", 9, 45));
  std::vector<J> e = hold_records(w, "order", "e");
  CHECK(e.size() == 1u && e[0].value("symbol", "") == "MMM");
  std::vector<J> r = hold_records(w, "refused");
  CHECK(r.size() == 1u && r[0].value("symbol", "") == "NNN" && r[0].value("why", "").find("cash") == 0);
}

// One entry per position (D20): a second ticket for the same ticker is refused, so is a ticket for a ticker the core
// holds by a plan; a ticker of its own again only after the first ticket is cancelled.
TEST(manual_buy_second_ticket_refused) {
  World w("hold_mtwo", "tam_public", allow_manual);
  aaa(w);
  w.src.bar("MMM", "2026-12-07", 20.00, 20.20, 19.80, 20.00);
  w.day("2026-12-07");
  w.day("2026-12-08");   // AAA bought by its plan
  hold_request(w, "20261208T170000-0001", "2026-12-08T17:00:00", J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 10}, {"limit", 19.0}});
  hold_request(w, "20261208T170001-0002", "2026-12-08T17:00:01", J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 20}, {"limit", 18.0}});
  hold_request(w, "20261208T170002-0003", "2026-12-08T17:00:02", J{{"action", "buy"}, {"symbol", "AAA"}, {"shares", 10}, {"limit", 49.0}});
  hold_request(w, "20261208T170003-0004", "2026-12-08T17:00:03", J{{"action", "cancel"}, {"symbol", "MMM"}});
  hold_request(w, "20261208T170004-0005", "2026-12-08T17:00:04", J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 20}, {"limit", 18.0}});
  w.mgr->cycle(AT("2026-12-08", 17, 5));
  CHECK_EQ(hold_answer(w, "20261208T170000-0001").value("status", ""), std::string("placed"));
  J b = hold_answer(w, "20261208T170001-0002"), c = hold_answer(w, "20261208T170002-0003");
  CHECK(b.value("status", "") == "refused" && b.value("reason", "").find("one plan per ticker") != std::string::npos);
  CHECK(c.value("status", "") == "refused" && c.value("reason", "").find("already held") != std::string::npos);
  CHECK_EQ(hold_answer(w, "20261208T170003-0004").value("status", ""), std::string("done"));
  CHECK_EQ(hold_answer(w, "20261208T170004-0005").value("status", ""), std::string("placed"));
  CHECK_EQ(w.book().state().tickets.size(), 1u);
  CHECK_EQ(w.book().state().tickets.begin()->second.shares, 20);
}

// Only a core whose core.json allows manual buys takes them (the old OSA: never its main core): hold.manual_buys false
// (the default; tam_public) refuses with the reason, and nothing is written to the book. The owner's hold cores
// (tam_private, fam_private) allow them; the PROD hold cores and the AI hold cores do not, and hold_ai is refused even
// with the setting on. The setting is typed.
TEST(manual_buy_refused_without_manual_buys) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// cancel: a ticket not adopted yet is dropped (no adoption the next morning); a ticket adopted but still waiting
// for its fill is retired "manual cancel" (its DAY buy is not placed again).
TEST(manual_buy_cancel_unfilled) {
  World w("hold_mcancel", "tam_public", allow_manual);
  for(const char *d : {"2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}) {
    w.src.bar("MMM", d, 20.00, 20.50, 19.50, 20.00);
    w.src.bar("NNN", d, 15.50, 15.80, 15.20, 15.50);
  }
  w.day("2026-12-07");
  hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 10}, {"limit", 19.0}});
  hold_request(w, "20261207T170001-0002", "2026-12-07T17:00:01", J{{"action", "buy"}, {"symbol", "NNN"}, {"shares", 10}, {"limit", 15.0}});
  hold_request(w, "20261207T170002-0003", "2026-12-07T17:00:02", J{{"action", "cancel"}, {"symbol", "MMM"}});
  w.mgr->cycle(AT("2026-12-07", 17, 5));
  CHECK_EQ(hold_answer(w, "20261207T170002-0003").value("status", ""), std::string("done"));
  CHECK_EQ(w.book().state().tickets.size(), 1u);
  w.day("2026-12-08");
  CHECK(manual_id(w.book(), "MMM") == nullptr);
  CHECK(manual_id(w.book(), "NNN") != nullptr);
  hold_request(w, "20261208T170000-0004", "2026-12-08T17:00:00", J{{"action", "cancel"}, {"symbol", "NNN"}});
  w.mgr->cycle(AT("2026-12-08", 17, 5));
  CHECK_EQ(hold_answer(w, "20261208T170000-0004").value("status", ""), std::string("done"));
  w.day("2026-12-09");
  CHECK(w.book().state().positions.empty());
  CHECK(w.fills().empty());
  std::vector<J> e = hold_records(w, "order", "e");
  CHECK(e.size() == 1u && e[0].value("symbol", "") == "NNN");   // 12/08 only
  CHECK(!w.book().state().closed.empty() && w.book().state().closed.back().reason == "manual cancel");
}

// ---- F14: the stops and the entry price as the old OSA has them (5-minute bars), the daily rule as the fallback ----

// The entry is priced at the old OSA's 09:40 trader cycle: the last 5-minute close by 09:40:20 (the 09:35 bar), not the
// previous close. HHH entry_high 52.00, the 12/07 close 50.50, the 12/08 09:35 bar closes at 49.00:
//   limit = min(52.00, 49.00 + 1% = 49.49) = 49.49 (the daily rule would have given min(52.00, 51.01) = 51.01);
//   size 2,500 / 49.49 = 50.5 -> 50 shares. The order works from the 09:45 bar (placed at 09:40:20): the 09:40 bar's
//   low 49.10 does not fill it, the 09:45 bar (open 49.60, low 49.30) fills 50 @ min(49.60, 49.49) = 49.49.
TEST(entry_priced_at_the_0940_cycle) {
  World w("hold_0940", "tam_public");
  w.src.add(plan_json("tam-HHH", "HHH", ISS, 52.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("HHH", "2026-12-07", 50.00, 50.80, 49.90, 50.50);
  w.src.bar("HHH", "2026-12-08", 50.00, 50.50, 48.80, 49.80);
  w.src.flat5("HHH", "2026-12-08", 49.80);
  w.src.bar5("HHH", "2026-12-08", 9, 30, 50.00, 50.50, 49.50, 49.60);
  w.src.bar5("HHH", "2026-12-08", 9, 35, 49.60, 49.70, 48.80, 49.00);
  w.src.bar5("HHH", "2026-12-08", 9, 40, 49.00, 49.60, 49.10, 49.50);
  w.src.bar5("HHH", "2026-12-08", 9, 45, 49.60, 49.90, 49.30, 49.80);
  w.day("2026-12-08");
  std::vector<std::string> want = {"2026-12-08 BUY 50@49.49 e"};
  CHECK(w.fills() == want);
  bool from5 = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl"))
    if(r.value("type", "") == "open") {
      CHECK_EQ(r["marks"]["HHH"].get<Px>(), px(49.00));
      from5 = r["marks_from"]["HHH"] == "5m 09:35";
      CHECK(from5);
    }
  CHECK_EQ(w.core().status(AT("2026-12-08", 17, 0))["daily_fallback_count"].get<int>(), 0);
}

// TAM on 5-minute bars against the daily rule. AAA has 5-minute bars, DDD (the same daily bars) has none, so DDD
// falls back to the daily rule; both: entry_high 50.00, stop 45.00, one target 55.00; 50 @ 50.00 on 12/08.
// 12/09's daily bar is open 50.50, high 55.20, low 44.00, close 46.00:
//   DDD (daily rule, the careful order): the stop before the target -> 50 @ min(50.50, 45.00) = 45.00: -250.00.
//   AAA (5-minute bars, the old OSA's order): the 09:45 bar reaches 55.20 first -> 50 @ 55.00 (t1): +250.00; the 10:00
//   bar's low 44.00 comes later, with nothing left to sell.
// The evening record lists DDD under daily_fallback, and the status counts it (the WARN line of the ready checks).
TEST(tam_stop_5_minute_bars_vs_daily_fallback) {
  World w("hold_5m_tam", "tam_public");
  for(const char *s : {"AAA", "DDD"}) {
    w.src.add(plan_json(std::string("tam-") + s, s, ISS, 50.00, 45.00, {{55.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
    w.src.bar(s, "2026-12-07", 50.40, 50.60, 50.10, 50.50);
    w.src.bar(s, "2026-12-08", 50.50, 50.60, 49.90, 50.10);
    w.src.bar(s, "2026-12-09", 50.50, 55.20, 44.00, 46.00);
  }
  w.src.flat5("AAA", "2026-12-08", 50.10);
  w.src.bar5("AAA", "2026-12-08", 9, 30, 50.50, 50.60, 50.20, 50.40);
  w.src.bar5("AAA", "2026-12-08", 9, 35, 50.40, 50.50, 50.10, 50.30);
  w.src.bar5("AAA", "2026-12-08", 9, 45, 50.20, 50.30, 49.90, 50.10);
  w.src.flat5("AAA", "2026-12-09", 46.00);
  w.src.bar5("AAA", "2026-12-09", 9, 30, 50.50, 50.80, 50.30, 50.60);
  w.src.bar5("AAA", "2026-12-09", 9, 35, 50.60, 50.80, 50.50, 50.70);
  w.src.bar5("AAA", "2026-12-09", 9, 40, 50.70, 50.90, 50.60, 50.70);
  w.src.bar5("AAA", "2026-12-09", 9, 45, 50.70, 55.20, 50.60, 55.00);
  w.src.bar5("AAA", "2026-12-09", 10, 0, 46.00, 46.00, 44.00, 44.50);
  w.day("2026-12-08");
  w.day("2026-12-09");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@55.0 t1",
                                   "2026-12-09 SELL 50@45.0 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(0.0));   // +250.00 - 250.00
  CHECK_EQ(w.book().state().closed.size(), 2u);
  J close;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl"))
    if(r.value("type", "") == "close") close = r;
  CHECK(close["daily_fallback"] == J::array({"DDD"}));
  CHECK(close["bars5"].contains("AAA"));
  J st;
  CHECK(read_json(w.prod_root + "/cores/h/hold/status.json", st));
  CHECK_EQ(st["daily_fallback_count"].get<int>(), 1);
  CHECK_EQ(st["daily_fallback_day"].get<std::string>(), std::string("2026-12-09"));
  // the rebuild from steps.jsonl reads the recorded 5-minute bars: the same book
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-09", 17, 0));
  CHECK(w.book().to_json() == live);
}

// The stop on a closed 5-minute bar, and the break-even stop from the next bar. EEE 50 @ 50.00 on 12/08 (targets
// 52.00 for half, 60.00 the rest). 12/09: the 09:45 bar reaches 52.20 -> 25 @ 52.00 (t1, +50.00); the stop goes to
// 50.00 x 1.0005 = 50.025 -> 50.03 and works from the 09:50 bar; the 10:00 bar opens at 49.00 under it -> the other
// 25 @ min(49.00, 50.03) = 49.00 (-25.00). Realized +25.00. (On the day's bar, the careful order would have sold
// all 50 at the old stop 45.00 before the target, or at 50.03 the next day.)
TEST(tam_breakeven_stop_on_5_minute_bars) {
  World w("hold_5m_be", "tam_public");
  w.src.add(plan_json("tam-EEE", "EEE", ISS, 50.00, 45.00, {{52.00, 0.5}, {60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("EEE", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("EEE", "2026-12-08", 50.50, 50.60, 49.90, 50.10);
  w.src.bar("EEE", "2026-12-09", 50.50, 52.20, 44.00, 48.00);
  w.src.flat5("EEE", "2026-12-08", 50.10);
  w.src.bar5("EEE", "2026-12-08", 9, 45, 50.20, 50.30, 49.90, 50.10);
  w.src.flat5("EEE", "2026-12-09", 48.00);
  w.src.bar5("EEE", "2026-12-09", 9, 30, 50.50, 50.80, 50.30, 50.60);
  w.src.bar5("EEE", "2026-12-09", 9, 35, 50.60, 50.80, 50.50, 50.70);
  w.src.bar5("EEE", "2026-12-09", 9, 40, 50.70, 50.90, 50.60, 50.70);
  w.src.bar5("EEE", "2026-12-09", 9, 45, 50.70, 52.20, 50.60, 51.50);
  w.src.bar5("EEE", "2026-12-09", 9, 50, 51.50, 51.60, 50.40, 50.50);
  w.src.bar5("EEE", "2026-12-09", 9, 55, 50.50, 50.60, 50.10, 50.20);
  w.src.bar5("EEE", "2026-12-09", 10, 0, 49.00, 49.20, 44.00, 48.00);
  w.day("2026-12-08");
  w.day("2026-12-09");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 25@52.0 t1", "2026-12-09 SELL 25@49.0 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(25.00));
  CHECK_EQ(w.book().state().closed.back().reason, std::string("stop 50.03 hit"));
}

// FAM's weekly close at 15:50 on Friday (the old OSA: the 15:50 trader cycle reads the last 5-minute close and sells at
// the market). FFF and GGG: 50 @ 100.00 on 12/08 (stop 90.00); Friday 12/11's daily bar closes at 90.50 (not under
// the stop). FFF has 5-minute bars: the 15:45 bar closes at 89.50 < 90.00 -> the check at 15:50:20 sells all 50 at
// the market, filled at the 15:55 bar's open 89.70: 50 x (89.70 - 100.00) = -515.00. GGG has none: the daily rule
// keeps it (close 90.50 >= 90.00).
TEST(fam_weekly_close_sells_friday_1550) {
  World w("hold_5m_fam", "fam_public", [](J &j) { j["hold"]["stop_rule"] = "plan"; });   // the weekly close
  for(const char *s : {"FFF", "GGG"}) {
    J p = plan_json(std::string("fam-") + s, s, "2026-12-07T21:30:00-05:00", 100.00, 90.00, {{150.00, 1.0}},
                    "2026-12-22T16:00:00-05:00", "2031-12-01T16:00:00-05:00");
    p["model"] = "fam";
    p["stop_rule"] = "weekly_close";
    p["breakeven_after"] = nullptr;
    w.src.add(p);
    w.src.bar(s, "2026-12-07", 101.00, 102.00, 100.50, 101.00);
    w.src.bar(s, "2026-12-08", 100.50, 101.00, 99.50, 100.00);
    w.src.bar(s, "2026-12-09", 98.00, 98.50, 94.00, 95.50);
    w.src.bar(s, "2026-12-10", 94.00, 95.00, 89.00, 92.00);
    w.src.bar(s, "2026-12-11", 92.00, 92.50, 89.40, 90.50);
  }
  w.src.flat5("FFF", "2026-12-11", 91.00);
  w.src.bar5("FFF", "2026-12-11", 15, 45, 90.20, 90.30, 89.40, 89.50);
  w.src.bar5("FFF", "2026-12-11", 15, 50, 89.50, 89.80, 89.40, 89.60);
  w.src.bar5("FFF", "2026-12-11", 15, 55, 89.70, 90.60, 89.60, 90.50);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"}) w.day(d);
  std::vector<std::string> want = {"2026-12-08 BUY 50@100.0 e", "2026-12-08 BUY 50@100.0 e", "2026-12-11 SELL 50@89.7 x"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-515.00));
  CHECK(w.book().state().positions.count("fam-GGG") && !w.book().state().positions.count("fam-FFF"));
  std::vector<std::string> exits = w.journal("exit");
  CHECK(exits.size() == 1 && exits[0] == "weekly close 89.50 under the stop 90.00 (15:50, 5-minute bars)");
  bool at1550 = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl"))
    if(r.value("type", "") == "exit") at1550 = r["time"] == "2026-12-11T15:50:20" && r["at"] == "now";
  CHECK(at1550);
}

// D43: the FAM weekly close is checked on the week's last trading day. The week of Christmas 2026: Friday 12/25 is a
// holiday, so the check is on Thursday 12/24, an early close (13:00): at 12:50:20, 10 minutes before the close. FFF:
// 50 @ 100.00 on Mon 12/21 (entry_weight 0.5 x plan_dollars 10,000 / 100.00; stop 90.00). Wed 12/23 closes at 89.80 and its
// 5-minute bars at 89.50, under the stop, but it is not the week's last day: kept. Thu 12/24: the 12:45 bar closes at
// 89.50 < 90.00 -> sold at the market at 12:50:20, filled at the 12:55 bar's open 89.70: 50 x (89.70 - 100.00) =
// -515.00.
TEST(fam_weekly_close_holiday_week_thursday_early_close) {
  auto fam = make_hold_model("fam_rules", "fam");
  CHECK_EQ(fam->weekly_check_at(D("2026-12-24")), cal::from_et(D("2026-12-24"), 12 * 60 + 50, 20));
  CHECK_EQ(fam->weekly_check_at(D("2026-12-23")), Ts(0));
  CHECK_EQ(fam->weekly_check_at(D("2026-12-18")), cal::from_et(D("2026-12-18"), 15 * 60 + 50, 20));   // a normal Friday
  CHECK_EQ(make_hold_model("tam_rules", "tam")->weekly_check_at(D("2026-12-24")), Ts(0));
  World w("hold_5m_fam_xmas", "fam_public", [](J &j) { j["hold"]["stop_rule"] = "plan"; });   // the weekly close
  fs::create_directories(w.prod_root + "/etc");   // simple fills: the repo's rules charge costs from 12/24 on (A435)
  std::ofstream(w.prod_root + "/etc/virtual_fills.json") << R"({"schema": "virtual_fills/1", "changes": []})";
  J p = plan_json("fam-FFF", "FFF", "2026-12-18T21:30:00-05:00", 100.00, 90.00, {{150.00, 1.0}}, "2026-12-23T16:00:00-05:00",
                  "2031-12-01T16:00:00-05:00");
  p["model"] = "fam";
  p["stop_rule"] = "weekly_close";
  p["breakeven_after"] = nullptr;
  w.src.add(p);
  w.src.bar("FFF", "2026-12-18", 101.00, 102.00, 100.50, 101.00);
  w.src.bar("FFF", "2026-12-21", 100.50, 101.00, 99.50, 100.00);
  w.src.bar("FFF", "2026-12-22", 98.00, 98.50, 94.00, 95.50);
  w.src.bar("FFF", "2026-12-23", 94.00, 95.00, 89.00, 89.80);
  w.src.bar("FFF", "2026-12-24", 90.00, 92.50, 89.40, 90.50);
  w.src.flat5("FFF", "2026-12-23", 89.50);
  w.src.flat5("FFF", "2026-12-24", 91.00);
  w.src.bar5("FFF", "2026-12-24", 12, 45, 90.20, 90.30, 89.40, 89.50);
  w.src.bar5("FFF", "2026-12-24", 12, 50, 89.50, 89.80, 89.40, 89.60);
  w.src.bar5("FFF", "2026-12-24", 12, 55, 89.70, 90.60, 89.60, 90.50);
  // D45: the hold step writes the books' symbols for the market feed: FFF while it is adopted or held, none once sold
  auto syms = [&]() {
    J j;
    read_json(hold_symbols_path(w.prod_root), j);
    return j.value("symbols", J::array()).dump() + " " + j.value("cores", J::object()).dump();
  };
  w.mgr->cycle(AT("2026-12-21", 9, 45));
  CHECK_EQ(syms(), std::string(R"(["FFF"] {"h":["FFF"]})"));
  w.mgr->cycle(AT("2026-12-21", 16, 45));
  for(const char *d : {"2026-12-22", "2026-12-23"}) w.day(d);
  CHECK_EQ(syms(), std::string(R"(["FFF"] {"h":["FFF"]})"));
  w.day("2026-12-24");
  CHECK_EQ(syms(), std::string(R"([] {"h":[]})"));
  std::vector<std::string> want = {"2026-12-21 BUY 50@100.0 e", "2026-12-24 SELL 50@89.7 x"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-515.00));
  std::vector<std::string> exits = w.journal("exit");
  CHECK(exits.size() == 1 && exits[0] == "weekly close 89.50 under the stop 90.00 (12:50, 5-minute bars)");
}
// the old OSA's feed lines as osa_prod reads them: 5-minute bars of the day only, a later line for the same
// bar replacing the earlier one, daily rows and a torn last line skipped, only bars closed by the time asked.
TEST(feed_bars_read_as_osa_reads_them) {
  std::string osa = osa_test::scratch("hold_feed");
  fs::create_directories(osa + "/market/feed/2026-12-11");
  Ts b930 = AT("2026-12-11", 9, 30), b935 = AT("2026-12-11", 9, 35), pre = AT("2026-12-11", 9, 25);
  auto line = [](const char *s, Ts ts, double c, int f) {
    return "{\"k\": \"m\", \"s\": \"" + std::string(s) + "\", \"ts\": " + std::to_string(ts) + ", \"o\": 10.0, \"h\": 11.0, \"l\": 9.5, \"c\": " +
           J(c).dump() + ", \"v\": 100.0, \"f\": " + std::to_string(f) + "}\n";
  };
  {
    std::ofstream f(osa + "/market/feed/2026-12-11/bars.jsonl");
    f << "{\"k\": \"d\", \"s\": \"META\", \"d\": \"2026-12-10\", \"o\": 1, \"h\": 1, \"l\": 1, \"c\": 1, \"v\": 1, \"f\": 1}\n";
    f << line("META", pre, 9.0, 1) << line("META", b930, 10.2, 0) << line("META", b930, 10.5, 1) << line("META", b935, 10.7, 1);
    f << line("META", AT("2026-12-10", 10, 0), 8.0, 1) << "{\"k\": \"m\", \"s\": \"MS";
  }
  OsaHoldSource src(osa, "fam", "");
  std::vector<Bar> v;
  CHECK(src.bars5("META", D("2026-12-11"), AT("2026-12-11", 9, 40), v));
  CHECK_EQ(v.size(), 3u);   // the bar of 09:25 too (A488): a core of the regular session leaves it out itself
  CHECK(v.size() == 3 && v[0].c == px(9.0) && v[1].c == px(10.5) && v[2].c == px(10.7));
  CHECK(src.bars5("META", D("2026-12-11"), AT("2026-12-11", 9, 37), v));
  CHECK_EQ(v.size(), 2u);   // the 09:35 bar is not closed at 09:37
  CHECK(!src.bars5("MS", D("2026-12-11"), AT("2026-12-11", 16, 0), v));
  std::ofstream(osa + "/market/feed/2026-12-11/bars.jsonl", std::ios::app) << "\", \"ts\": " << b930 << ", \"o\": 5, \"h\": 5, \"l\": 5, \"c\": 5, \"v\": 1, \"f\": 1}\n";
  CHECK(src.bars5("MS", D("2026-12-11"), AT("2026-12-11", 16, 0), v));   // the torn line, whole now
}

// sell_on_drop (A33): a held position whose plan drops out of the model's book (its top 10). true (the default,
// the old OSA): sold at the next trading pass (A467; it waited for the 12/10 open); AAA 50 @ 50.00, gone on 12/09 -> 50 @
// that day's 51.00 (the daily rule): +50.00. false: kept
// on its own levels; the target 55.00 sells it on 12/10 (high 55.50): +250.00.
TEST(sell_on_drop_true_and_false) {
  for(bool sod : {true, false}) {
    World w(sod ? "hold_drop_t" : "hold_drop_f", "tam_public", [&](J &j) { j["hold"]["sell_on_drop"] = sod; });
    w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{55.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
    w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
    w.src.bar("AAA", "2026-12-08", 50.50, 50.60, 49.90, 50.10);
    w.src.bar("AAA", "2026-12-09", 51.00, 52.00, 50.80, 52.00);
    w.src.bar("AAA", "2026-12-10", 53.00, 55.50, 52.80, 55.20);
    w.day("2026-12-08");
    w.src.list.clear();   // out of the top 10
    w.day("2026-12-09");
    w.day("2026-12-10");
    std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", sod ? "2026-12-09 SELL 50@51.0 x" : "2026-12-10 SELL 50@55.0 t1"};
    CHECK(w.fills() == want);
    CHECK_EQ(w.book().realized(), px(sod ? 50.00 : 250.00));
  }
  {   // a change of the key is used by the next step (no restart): false before the pass that sees the drop
    World w("hold_drop_live", "tam_public");
    w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{55.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
    w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
    w.src.bar("AAA", "2026-12-08", 50.50, 50.60, 49.90, 50.10);
    w.src.bar("AAA", "2026-12-09", 51.00, 52.00, 50.80, 52.00);
    w.src.bar("AAA", "2026-12-10", 53.00, 54.00, 52.80, 53.20);
    w.day("2026-12-08");
    w.src.list.clear();
    J j;
    read_json(w.prod_root + "/cores/h/core.json", j);
    j["hold"]["sell_on_drop"] = false;
    w.write(j);
    w.mgr->cycle(AT("2026-12-09", 9, 45));
    w.mgr->cycle(AT("2026-12-09", 16, 45));
    w.day("2026-12-10");
    CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 50);
    CHECK(w.journal("exit").empty());
  }
  // typed like every key
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_public/core.json", j);
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(j, c, e) && c.hold.sell_on_drop);
  j["hold"]["sell_on_drop"] = "yes";
  CHECK(!load_core_config(j, c, e));
  j["hold"]["sell_on_drop"] = false;
  CHECK(load_core_config(j, c, e) && !c.hold.sell_on_drop);
}

// ---- A32: hold_ai, the AI hold core ----

// A model with a cost per call (tests only; never a real AI call)
class CostStub : public AiModel {
public:
  CostStub(J d, double cost) : d_(std::move(d)), cost_(cost) {}
  ModelReply decide(const std::string &, const J &context, const std::string &, Ts) override {
    calls++;
    last_context = context;
    ModelReply r;
    r.ok = true;
    r.fresh = true;
    r.decision = d_;
    r.cost_usd = cost_;
    return r;
  }
  ModelReply review(const std::string &, const J &context, const std::string &, Ts) override {
    reviews++;
    last_review = context;
    ModelReply r;
    r.error = "no review here";
    return r;
  }
  bool can_review() const override { return true; }
  int calls = 0, reviews = 0;
  J last_context, last_review;

private:
  J d_;
  double cost_;
};

J ai_plan(const char *t, double buy, double stop, std::vector<double> targets, J size) {
  J tg = J::array();
  for(double x : targets) tg.push_back(J{{"price", x}, {"part", 1.0}});
  J e{{"ticker", t}, {"buy", buy}, {"targets", tg}, {"setup", "test setup"}, {"reason", "[test] a test plan"}};
  if(stop > 0) e["stop"] = stop;
  for(auto it = size.begin(); it != size.end(); ++it) e[it.key()] = it.value();
  return e;
}

void ai_bars(MemSource &src) {
  src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  src.bar("AAA", "2026-12-08", 50.50, 50.60, 49.80, 50.10);
  src.bar("AAA", "2026-12-09", 51.00, 51.50, 50.80, 51.20);
  src.bar("BBB", "2026-12-07", 0.50, 0.52, 0.49, 0.50);
  src.bar("BBB", "2026-12-08", 0.50, 0.51, 0.49, 0.50);
  src.bar("BBB", "2026-12-09", 0.50, 0.51, 0.49, 0.50);
  src.bar("CCC", "2026-12-07", 20.00, 20.20, 19.90, 20.10);
  src.bar("CCC", "2026-12-08", 20.10, 20.20, 19.90, 20.00);
  src.bar("CCC", "2026-12-09", 20.00, 20.20, 19.90, 20.00);
  src.bar("DDD", "2026-12-07", 10.00, 10.10, 9.90, 10.00);
  src.bar("DDD", "2026-12-08", 10.00, 10.10, 9.90, 10.00);
}

// hold_ai in virtual (D18): no max_exposure (6,000 here), no max_open_plans (1), no min_price (1.00), only the cash.
// The AI's 12/08 plans: AAA 200 shares @ 50.00 (10,000 > max_exposure), BBB 1,000 @ 0.50 (under min_price), CCC
// $3,000 @ 20.00 (= 150 shares, a third plan), DDD 100,000 @ 10.00 (1,000,000: more than the cash, refused "cash").
// Filled on 12/08: cash 50,000 - 10,000 - 500 - 3,000 = 36,500. 12/09 the AI exits AAA: sold at the next bar after
// 09:40:20, the day's open 51.00: 200 x +1.00 = +200.00, recorded in the core's own AI memory (setup "test setup").
// The daily review runs at the evening step (the stub's notes saved as a new version, cost 0.25 recorded as an
// ai_review step, so a rebuild counts it once). The context told the AI "risk.mode" own.
TEST(hold_ai_virtual_has_no_caps) {
  World w("hold_ai_virtual", "tam_ai", [](J &j) {
    j["enabled"] = true;
    j["ai"]["backend"] = "stub";
    j["ai"]["memory"] = true;   // A223: the repo cores ship without the review (one call a day)
    j["hold"]["max_exposure"] = 6000;
    j["hold"]["plan_dollars"] = 5000;
    j["hold"]["max_open_plans"] = 1;
  });
  ai_bars(w.src);
  CostStub day1(J{{"schema", "hold_plan/1"},
                  {"plans", J::array({ai_plan("AAA", 50.00, 45.00, {60.00}, J{{"shares", 200}}),
                                      ai_plan("BBB", 0.50, 0.40, {}, J{{"shares", 1000}}),
                                      ai_plan("CCC", 20.00, 0, {25.00}, J{{"dollars", 3000}}),
                                      ai_plan("DDD", 10.00, 9.00, {}, J{{"shares", 100000}})})}},
                0.0);
  w.mgr->set_ai_model("h", &day1);
  w.day("2026-12-08");
  std::vector<std::string> want = {"2026-12-08 BUY 200@50.0 e", "2026-12-08 BUY 1000@0.5 e", "2026-12-08 BUY 150@20.0 e"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().state().cash, px(36500.00));
  std::vector<std::string> refused = w.journal("refused");
  CHECK(refused.size() == 1 && refused[0].rfind("cash", 0) == 0);
  CHECK(w.book().state().skipped.empty());
  // A490: the review is told what the day was
  J rv = day1.last_review["results"], td = day1.last_review["today"];
  CHECK_EQ(day1.reviews, 1);
  CHECK_EQ(rv.value("fills_today_total", 0), 3);
  CHECK(rv["entries_proposed_today"].get<int>() >= 4);
  CHECK_EQ(rv["holding_now"].size(), size_t(3));
  CHECK(rv["holding_now"][0].value("setup", "") == "test setup" && rv["holding_now"][0].contains("stop"));
  CHECK(td.value("decisions_total", 0) >= 1 && td["decisions"][0]["decision"]["plans"].size() == 4);
  CHECK(td.value("refused_total", 0) >= 1 && td["decision_counts"].value("ok", 0) >= 1);
  CHECK_EQ(day1.last_context["risk"]["mode"].get<std::string>(), std::string("own"));
  CHECK_EQ(day1.last_context["book"].get<std::string>(), std::string("tam"));
  StubModel day2(J{{"schema", "hold_plan/1"}, {"exit", J::array({"AAA"})}});
  day2.set_review("# notes\nexits on the AI's own call\n", "", 0.25);
  w.mgr->set_ai_model("h", &day2);
  w.day("2026-12-09");
  want.push_back("2026-12-09 SELL 200@51.0 x");
  CHECK(w.fills() == want);
  CHECK_EQ(day2.last_review_context["results"].value("fills_today_total", 0), 1);   // the day's own fills only
  CHECK_EQ(w.book().realized(), px(200.00));
  AiMemory *mem = w.core().ai_memory();
  CHECK(mem != nullptr);
  if(mem) {
    std::vector<TradeRecord> tr = mem->trades();
    CHECK(tr.size() == 1 && tr[0].symbol == "AAA" && tr[0].setup == "test setup" && tr[0].pnl == 200.0);
    CHECK_EQ(mem->current_version(), std::string("2026-12-09_1"));
  }
  CHECK_EQ(w.book().state().ai_cost, 0.25);
  // A490: the day is reviewed once; asked again (here after midnight) it is reviewed anew, as a new version, the trade kept once
  w.mgr->cycle(AT("2026-12-09", 18, 0));
  CHECK_EQ(day2.reviews, 1);
  day2.set_review("# notes\ncorrected\n", "", 0.25);
  const std::string ask = review_again_path(w.prod_root, "h");
  CHECK(atomic_write(ask, "{}\n"));
  w.mgr->cycle(AT("2026-12-10", 0, 30));
  CHECK_EQ(day2.reviews, 2);
  CHECK(!fs::exists(ask));
  CHECK(day2.last_review_context.contains("earlier_review"));
  CHECK_EQ(day2.last_review_context["results"].value("fills_today_total", 0), 1);
  if(mem) {
    CHECK_EQ(mem->current_version(), std::string("2026-12-09_2"));
    CHECK_EQ(mem->trades().size(), size_t(1));
  }
  w.mgr->cycle(AT("2026-12-10", 0, 31));
  CHECK_EQ(day2.reviews, 2);
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 0, 32));
  CHECK(w.book().to_json() == live);
}

// A463 / A468: the AI changes what it holds, in any direction. 12/08 it buys AAA 100 @ 50.00 (stop 45, target 60) and CCC
// 100 @ 20.00 (no stop, no target). 12/09 (the last prices 50.10 and 20.00) AAA: stop 48, target 58, last day 12/31; CCC: a
// stop at 21 is over the last price, no order: left out, its two targets (equal parts) and its day in 2030 are taken;
// ZZZ, which it does not hold: written down. A bad entry does not cost the day's plan (BBB is bought). 12/10 AAA's stop
// goes down to 46, its target up to 70 and its last day away: all taken. 12/11 AAA trades down to 47: held. 12/14 the
// stop is taken away, its targets too: at 40 it is held still. 12/15 half of it is sold at the open, 41.00: 50 x -9.00. The rebuilt
// book is the same.
TEST(a468_the_ai_changes_what_it_holds_either_way) {
  World w("hold_ai_adjust", "tam_ai", [](J &j) {
    j["enabled"] = true;
    j["ai"]["backend"] = "stub";
  });
  ai_bars(w.src);
  w.src.bar("AAA", "2026-12-10", 51.00, 51.50, 50.80, 51.20);
  w.src.bar("AAA", "2026-12-11", 50.00, 50.20, 47.00, 47.50);
  w.src.bar("AAA", "2026-12-14", 47.00, 47.20, 40.00, 41.00);
  w.src.bar("AAA", "2026-12-15", 41.00, 41.50, 40.80, 41.20);
  for(const char *d : {"2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"}) {
    w.src.bar("BBB", d, 0.50, 0.51, 0.49, 0.50);
    w.src.bar("CCC", d, 20.00, 20.20, 19.90, 20.00);
  }
  const std::string AAA = "ai-2026-12-08-AAA", CCC = "ai-2026-12-08-CCC";
  CostStub day1(J{{"schema", "hold_plan/1"},
                  {"plans", J::array({ai_plan("AAA", 50.00, 45.00, {60.00}, J{{"shares", 100}}),
                                      ai_plan("CCC", 20.00, 0, {}, J{{"shares", 100}})})}},
                0.0);
  w.mgr->set_ai_model("h", &day1);
  w.day("2026-12-08");
  CHECK(w.book().state().positions.at(CCC).plan.max_hold == hold_no_end());   // no last day unless the AI names one
  CostStub day2(J{{"schema", "hold_plan/1"},
                  {"plans", J::array({ai_plan("BBB", 0.50, 0.40, {}, J{{"shares", 1000}})})},
                  {"adjust", J::array({J{{"ticker", "AAA"}, {"stop", 48.0}, {"targets", J::array({58.0})}, {"max_hold", "2026-12-31"}},
                                       J{{"ticker", "CCC"}, {"stop", 21.0}, {"targets", J::array({22.0, 24.0})}, {"max_hold", "2030-01-02"}},
                                       J{{"ticker", "ZZZ"}, {"stop", 5.0}}, J("nonsense")})}},
                0.0);
  w.mgr->set_ai_model("h", &day2);
  w.day("2026-12-09");
  CHECK_EQ(day2.last_context["positions"][0]["targets"][0]["price"].get<double>(), 60.0);   // what the AI was shown
  const HoldPosition &a = w.book().state().positions.at(AAA);
  CHECK_EQ(a.stop, px(48.00));
  CHECK_EQ(a.plan.stop, px(45.00));
  CHECK_EQ(a.plan.targets.at(0).price, px(58.00));
  CHECK_EQ(cal::et_iso(a.plan.max_hold).substr(0, 10), std::string("2026-12-31"));
  const HoldPosition &c = w.book().state().positions.at(CCC);
  CHECK_EQ(c.stop, 0);
  CHECK_EQ(cal::et_iso(c.plan.max_hold).substr(0, 10), std::string("2030-01-02"));
  CHECK(c.plan.targets.size() == 2 && c.plan.targets[0].price == px(22.00) && c.plan.targets[0].part == 0.5 && c.plan.targets[1].price == px(24.00));
  CHECK(w.book().state().positions.count("ai-2026-12-09-BBB") == 1);
  CHECK_EQ(w.journal("adjust").size(), 4u);
  CostStub day3(J{{"schema", "hold_plan/1"}, {"adjust", J::array({J{{"ticker", "AAA"}, {"stop", 46.0}, {"targets", J::array({70.0})}, {"max_hold", "none"}}})}}, 0.0);
  w.mgr->set_ai_model("h", &day3);
  w.day("2026-12-10");
  CHECK_EQ(w.book().state().positions.at(AAA).stop, px(46.00));
  CHECK_EQ(w.book().state().positions.at(AAA).plan.targets.at(0).price, px(70.00));
  CHECK(w.book().state().positions.at(AAA).plan.max_hold == hold_no_end());
  w.restart();   // its own stop is in book.json
  CostStub none(J{{"schema", "hold_plan/1"}}, 0.0);
  w.mgr->set_ai_model("h", &none);
  w.day("2026-12-11");
  CHECK_EQ(w.book().state().positions.at(AAA).stop, px(46.00));
  CostStub off(J{{"schema", "hold_plan/1"}, {"adjust", J::array({J{{"ticker", "AAA"}, {"stop", "none"}, {"targets", J::array()}}})}}, 0.0);
  w.mgr->set_ai_model("h", &off);
  w.day("2026-12-14");
  CHECK_EQ(w.book().state().positions.at(AAA).shares, 100);
  CHECK(w.book().state().positions.at(AAA).stop == 0 && w.book().state().positions.at(AAA).plan.targets.empty());
  w.restart();
  CostStub half(J{{"schema", "hold_plan/1"}, {"exit", J::array({J{{"ticker", "AAA"}, {"part", 0.5}}, J{{"ticker", "ZZZ"}, {"shares", 5}}})}}, 0.0);
  w.mgr->set_ai_model("h", &half);
  w.day("2026-12-15");
  CHECK_EQ(w.book().state().positions.at(AAA).shares, 50);
  CHECK_EQ(w.book().realized(), px(-450.00));
  CHECK_EQ(w.journal("ai_not_taken").size(), 1u);   // ZZZ
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-15", 17, 0));
  CHECK(w.book().to_json() == live);
}

// A day made before A468 (rules 3) is replayed under its own rules: a stop is only raised, a target only lowered, the last
// day only brought forward (A463)
TEST(a468_an_older_record_keeps_its_rules) {
  HoldBook book{HoldSettings()};
  HoldPlan p = hold_ai_plans(J{{"plans", J::array({ai_plan("AAA", 50.00, 45.00, {60.00}, J{{"shares", 100}})})}}, D("2026-12-08"), AT("2026-12-08", 9, 40), "tam").at(0);
  book.mark("AAA", px(50.00));
  book.adopt(p, AT("2026-12-08", 9, 40));
  const J lower{{"ticker", "AAA"}, {"stop", 44.0}, {"targets", J::array({65.0})}};
  book.adjust(p.id, lower, AT("2026-12-09", 9, 40));
  CHECK(book.state().positions.at(p.id).stop == px(45.00) && book.state().positions.at(p.id).plan.targets.at(0).price == px(60.00));
  book.change(p.id, lower, AT("2026-12-09", 9, 40));
  CHECK(book.state().positions.at(p.id).stop == px(44.00) && book.state().positions.at(p.id).plan.targets.at(0).price == px(65.00));
}

// A468: the AI's plan is used as it gives it. AAA: the buy at 60 over the last price 50.50 is a limit at 60, not at the last
// price + 1%; its only target sells half and the rest is held. BBB: a plan with its stop over the buy is left out alone.
// CCC: 15.00 good until 12/10: bought on 12/09 at 15.00. FAR: a stock with no price here yet is ordered all the same.
TEST(a468_the_ais_plan_is_taken_as_given) {
  World w("hold_ai_own", "fam_ai", [](J &j) {
    j["enabled"] = true;
    j["ai"]["backend"] = "stub";
  });
  ai_bars(w.src);
  w.src.bar("AAA", "2026-12-08", 58.00, 62.50, 50.00, 60.00);
  w.src.bar("CCC", "2026-12-09", 16.00, 16.20, 14.90, 15.50);
  w.src.bar("FAR", "2026-12-08", 5.00, 5.10, 4.90, 5.00);
  J half = ai_plan("AAA", 60.00, 40.00, {62.00}, J{{"shares", 100}}), wait = ai_plan("CCC", 15.00, 0, {}, J{{"shares", 100}});
  half["targets"][0]["part"] = 0.5;
  wait["good_until"] = "2026-12-10";
  CostStub day1(J{{"schema", "hold_plan/1"},
                  {"plans", J::array({half, ai_plan("BBB", 0.50, 0.60, {}, J{{"shares", 1000}}), wait, ai_plan("FAR", 5.00, 0, {}, J{{"shares", 10}})})}},
                0.0);
  w.mgr->set_ai_model("h", &day1);
  w.mgr->cycle(AT("2026-12-08", 9, 45));
  bool at60 = false, far = false;
  for(const Order *o : w.book().open_orders()) {
    at60 = at60 || (o->in.symbol == "AAA" && o->in.side == Side::Buy && o->in.limit == px(60.00));
    far = far || (o->in.symbol == "FAR" && o->in.limit == px(5.00));
  }
  CHECK(at60 && far);
  w.mgr->cycle(AT("2026-12-08", 16, 45));
  CHECK_EQ(w.journal("ai_not_taken").size(), 1u);
  CHECK(!w.book().state().positions.count("ai-2026-12-08-BBB"));
  CHECK(w.book().state().positions.count("ai-2026-12-08-CCC") && w.book().state().positions.at("ai-2026-12-08-CCC").shares == 0);
  CHECK_EQ(w.book().state().positions.at("ai-2026-12-08-AAA").shares, 100);   // a daily bar: the target from the next day on
  w.src.bar("AAA", "2026-12-09", 61.00, 63.00, 60.50, 62.00);
  w.src.bar("FAR", "2026-12-09", 5.00, 5.10, 4.90, 5.00);
  CostStub none(J{{"schema", "hold_plan/1"}}, 0.0);
  w.mgr->set_ai_model("h", &none);
  w.day("2026-12-09");
  CHECK_EQ(w.book().state().positions.at("ai-2026-12-08-AAA").shares, 50);
  CHECK_EQ(w.book().state().positions.at("ai-2026-12-08-CCC").shares, 100);
}

// A462: the context's facts, from files as the plan run, the feed and the news service write them. The step is at 09:40 on
// 12/08 (14:40 UTC): a story of 14:00 is told, one published at 15:00 and one fetched at 14:50 are not known yet, one of
// 12/03 is over 5 days old, one about another stock is left out, a line cut short is skipped.
TEST(a462_the_ai_is_told_the_news_and_the_facts) {
  World w("hold_ai_facts", "tam_ai", [](J &j) {
    j["enabled"] = true;
    j["ai"]["backend"] = "stub";
  });
  const std::string osa = w.prod_root + "/osa", rep = osa + "/screeners/tam/reports";
  fs::create_directories(rep);
  fs::create_directories(osa + "/market/inputs");
  fs::create_directories(osa + "/var/osa_hold/tam");
  fs::create_directories(w.prod_root + "/news/items");
  J p = plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR);
  p["name"] = "Triple A Inc";
  p["rating"] = "BUY";
  p["reasons"] = "above the 50 day average; volume up 71%";
  p["warnings"] = J{{"trend", J{{"level", "WATCH"}, {"text", "under the 21 day EMA"}, {"since", "2026-12-04"}}}};
  std::ofstream(rep + "/tam_plans.json") << J{{"active", J{{"tam-AAA", p}}}, {"closed", J::array()}}.dump();
  std::ofstream(rep + "/tam_candidates.csv") << "Ticker,Name,Reasons,Sector,Next_Earnings\n"
                                                "AAA,\"Triple A, Inc\",\"one, two\",Technology,2026-12-17\nBBB,B,x,Energy,\n";
  std::ofstream(osa + "/market/inputs/inputs.json")
      << R"({"updated": "2026-12-08T09:30:00", "symbols": {"AAA": {"industry": "Software", "shortPercentOfFloat": 0.125, "shortRatio": 3.4}}})";
  J rows = J::array();
  for(long z = cal::days_from_civil(D("2026-11-02")); z <= cal::days_from_civil(D("2026-12-07")); z++) {
    cal::Date d = cal::civil_from_days(z);
    if(!cal::is_trading_day(d)) continue;
    bool last = cal::iso(d) == "2026-12-07";
    rows.push_back(J::array({cal::iso(d), 50.0, 51.0, 49.0, last ? 55.0 : 50.0, last ? 300000 : 100000}));
  }
  std::ofstream(osa + "/var/osa_hold/tam/bars_latest.json") << J{{"1d", J{{"AAA", rows}}}}.dump();
  auto item = [](const char *syms, const char *t, const char *fetched, const char *title) {
    return std::string("{\"id\":\"1\",\"symbols\":[") + syms + "],\"time\":\"" + t + "\",\"title\":\"" + title +
           "\",\"publisher\":\"Wire\",\"kind\":\"news\",\"tags\":[],\"fetched\":\"" + fetched + "\",\"rating\":\"up_little\"}\n";
  };
  std::ofstream(w.prod_root + "/news/items/2026-12-08.jsonl")
      << item("\"AAA\",\"QQQ\"", "2026-12-08T14:00:00Z", "2026-12-08T14:00:09Z", "Triple A wins an order")
      << item("\"AAA\"", "2026-12-08T15:00:00Z", "2026-12-08T15:00:09Z", "later") << item("\"AAA\"", "2026-12-08T14:10:00Z", "2026-12-08T14:50:00Z", "seen later")
      << item("\"QQQ\"", "2026-12-08T14:00:00Z", "2026-12-08T14:00:09Z", "another stock") << "{\"id\":\"2\",\"symbols\":[\"AAA\"],\"ti";
  std::ofstream(w.prod_root + "/news/items/2026-12-07.jsonl") << item("\"AAA\"", "2026-12-07T21:00:00Z", "2026-12-07T21:00:09Z", "yesterday");
  std::ofstream(w.prod_root + "/news/items/2026-12-03.jsonl") << item("\"AAA\"", "2026-12-03T21:00:00Z", "2026-12-03T21:00:09Z", "too old");
  OsaHoldSource files(osa, "tam", "");
  w.mgr->set_source("h", &files);
  CostStub ai(J{{"schema", "hold_plan/1"}}, 0.0);
  w.mgr->set_ai_model("h", &ai);
  w.mgr->cycle(AT("2026-12-08", 9, 45));
  CHECK_EQ(ai.calls, 1);
  const J f = ai.last_context["facts"].value("AAA", J::object());
  CHECK_EQ(f.value("name", ""), std::string("Triple A, Inc"));
  CHECK_EQ(f.value("sector", ""), std::string("Technology"));
  CHECK_EQ(f.value("industry", ""), std::string("Software"));
  CHECK_EQ(f.value("next_earnings", ""), std::string("2026-12-17"));
  CHECK_EQ(f.value("short_interest", J::object()).value("short_pct_of_float", 0.0), 12.5);
  CHECK_EQ(f.value("plan", J::object()).value("reasons", ""), std::string("above the 50 day average; volume up 71%"));
  CHECK_EQ(f.value("plan", J::object()).value("warnings", J::object()).value("trend", J::object()).value("level", ""), std::string("WATCH"));
  const J pr = f.value("price", J::object());
  CHECK_EQ(pr.value("change_1d_pct", -1.0), 0.0);    // the last price is that close: 55 against 55
  CHECK_EQ(pr.value("change_5d_pct", -1.0), 10.0);   // 55 against 50
  CHECK_EQ(pr.value("volume_ratio", 0.0), 3.0);
  const J n = f.value("news", J::array());
  CHECK_EQ(n.size(), 2u);
  if(n.size() == 2) {
    CHECK_EQ(n[0].value("title", ""), std::string("Triple A wins an order"));
    CHECK_EQ(n[0].value("tickers", 0), 2);
    CHECK_EQ(n[0].value("time", "").substr(0, 16), std::string("2026-12-08T09:00"));
    CHECK_EQ(n[1].value("title", ""), std::string("yesterday"));
  }
  CHECK(!ai.last_context["facts"].contains("QQQ") && !ai.last_context["facts"].contains("BBB"));
}

// The cost cap (kept in virtual): ai.max_cost_usd_per_day 1.00; the morning call costs 1.00, so the evening review
// is skipped ("max_cost_usd_per_day reached"); a malformed decision is rejected whole (nothing adopted).
TEST(hold_ai_cost_cap_and_plan_check) {
  World w("hold_ai_cap", "tam_ai", [](J &j) {
    j["enabled"] = true;
    j["ai"]["backend"] = "stub";
    j["ai"]["memory"] = true;   // A223: the repo cores ship without the review (one call a day)
    j["ai"]["max_cost_usd_per_day"] = 1.0;
  });
  ai_bars(w.src);
  CostStub good(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("CCC", 20.00, 18.00, {25.00}, J::object())})}}, 1.0);
  w.mgr->set_ai_model("h", &good);
  w.day("2026-12-08");
  CHECK_EQ(good.calls, 1);
  CHECK_EQ(good.reviews, 0);
  std::vector<std::string> want = {"2026-12-08 BUY 250@20.0 e"};   // the default size: plan_dollars 5,000 / 20.00
  CHECK(w.fills() == want);
  bool skipped = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl"))
    if(r.value("type", "") == "ai_review") skipped = r["result"] == "skipped" && r["why"] == "max_cost_usd_per_day reached";
  CHECK(skipped);
  CostStub bad(J{{"schema", "hold_plan/9"}, {"plans", J::array({J{{"ticker", "AAA"}, {"buy", 50.0}, {"stop", 45.0}}})}}, 0.0);
  w.mgr->set_ai_model("h", &bad);
  w.mgr->cycle(AT("2026-12-09", 9, 45));
  bool rejected = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl"))
    if(r.value("type", "") == "open" && r["day"] == "2026-12-09") rejected = r["ai"]["result"] == "rejected";
  CHECK(rejected);
  CHECK(!w.book().state().positions.count("ai-2026-12-09-AAA"));
}

// D55 (owner, 12/15): once a core is PROD it is capped like a live core. The same hold_ai day as
// hold_ai_virtual_has_no_caps, but the core is the production core in cores/registry.json: max_open_plans 1 takes
// only AAA, whose 10,000 is over max_exposure 6,000 (refused), so nothing is bought; the AI is told the rules mode.
// Removed from the registry, the next day it is free again (the manager reads the registry every cycle).
TEST(hold_ai_production_is_capped_in_virtual) {
  World w("hold_ai_prod", "tam_ai", [](J &j) {
    j["enabled"] = true;
    j["ai"]["backend"] = "stub";
    j["hold"]["max_exposure"] = 6000;
    j["hold"]["plan_dollars"] = 5000;
    j["hold"]["max_open_plans"] = 1;
  });
  std::ofstream(w.prod_root + "/cores/registry.json") << "{\"production\": \"h\"}\n";
  ai_bars(w.src);
  CostStub day1(J{{"schema", "hold_plan/1"},
                  {"plans", J::array({ai_plan("AAA", 50.00, 45.00, {60.00}, J{{"shares", 200}}),
                                      ai_plan("BBB", 0.50, 0.40, {}, J{{"shares", 1000}}),
                                      ai_plan("CCC", 20.00, 0, {25.00}, J{{"dollars", 3000}})})}},
                0.0);
  w.mgr->set_ai_model("h", &day1);
  w.day("2026-12-08");
  CHECK(w.fills().empty());
  CHECK(!w.book().state().skipped.empty());   // max_open_plans 1
  CHECK(day1.last_context["risk"].value("mode", "") != std::string("own"));
  bool capped = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl"))
    if(r.value("type", "") == "open" && r["day"] == "2026-12-08") capped = r["capped"].get<bool>();
  CHECK(capped);
  // a dev core again: free
  std::ofstream(w.prod_root + "/cores/registry.json") << "{\"production\": \"\"}\n";
  CostStub day2(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("DDD", 10.00, 9.00, {}, J{{"shares", 100}})})}}, 0.0);
  w.mgr->set_ai_model("h", &day2);
  w.day("2026-12-09");
  CHECK_EQ(day2.last_context["risk"]["mode"].get<std::string>(), std::string("own"));
}

// hold_ai with its caps (paper / live; this build still refuses a hold core in paper or live on load, so the step is
// run directly): max_open_plans 1 skips the second plan, max_exposure 6,000 refuses AAA's 10,000, min_price 1.00
// keeps BBB (0.50) from buying, and a ticker already held is refused ("the ticker is held by another plan", one plan per ticker).
TEST(hold_ai_live_keeps_its_caps) {
  CHECK(!hold_capped(ModelType::HoldAi, RunMode::Virtual));
  CHECK(hold_capped(ModelType::HoldAi, RunMode::Paper));
  CHECK(hold_capped(ModelType::HoldAi, RunMode::Live));
  CHECK(hold_capped(ModelType::TamRules, RunMode::Virtual));
  CHECK(hold_capped(ModelType::HoldAi, RunMode::Virtual, true));   // the production core: capped in virtual too (D55)
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_ai/core.json", j);
  regular_day(j);
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(load_core_config(j, c, e) && c.model == ModelType::HoldAi && !c.enabled && c.ai.prompt_file == "hold_plan.md");
  J live = j;
  live["run_mode"] = "live";
  live["broker"] = "alpaca";   // no-feeds-ok: a broker account name
  CHECK(!load_core_config(live, c, e));
  HoldSettings s;
  s.virtual_cash = 50000;
  s.max_exposure = 6000;
  s.plan_dollars = 5000;
  s.max_open_plans = 1;
  s.min_price = 1;   // the AI hold cores' own core.json value (the default 0 is no price rule)
  auto run = [&](std::vector<J> plans_json, bool capped) {
    HoldBook book(s);
    HoldAi model(HoldRules::StopRule::DailyLow);
    HoldStep st;
    st.day = D("2026-12-08");
    st.now = AT("2026-12-08", 9, 40) + 20;
    st.capped = capped;
    J d{{"schema", "hold_plan/1"}, {"plans", plans_json}};
    CHECK_EQ(validate_hold_plan(d), std::string());
    std::vector<HoldPlan> plans = hold_ai_plans(d, st.day, st.now, "tam");
    for(const HoldPlan &p : plans) book.mark(p.symbol, p.entry_high);
    model.on_open(book, st, plans);
    return book;
  };
  HoldBook a = run({ai_plan("AAA", 50.00, 45.00, {60.00}, J{{"shares", 200}}), ai_plan("CCC", 20.00, 0, {}, J::object())}, true);
  CHECK_EQ(a.state().skipped.size(), 1u);              // max_open_plans 1
  CHECK(a.open_orders().empty());                     // 10,000 over max_exposure 6,000: refused
  HoldBook b = run({ai_plan("BBB", 0.50, 0.40, {}, J{{"shares", 1000}})}, true);
  CHECK(b.open_orders().empty());                     // under min_price
  HoldBook b2 = run({ai_plan("BBB", 0.50, 0.40, {}, J{{"shares", 1000}})}, false);
  CHECK_EQ(b2.open_orders().size(), 2u);              // virtual: the buy and its stop
  s.max_open_plans = 5;
  HoldBook t = run({ai_plan("CCC", 20.00, 0, {}, J{{"shares", 10}}), ai_plan("CCC", 19.00, 0, {}, J{{"shares", 10}})}, true);
  CHECK(t.state().skipped.size() == 1 && t.state().skipped.begin()->second == "the ticker is held by another plan");
  HoldBook v = run({ai_plan("CCC", 20.00, 0, {}, J{{"shares", 10}}), ai_plan("CCC", 19.00, 0, {}, J{{"shares", 10}})}, false);
  CHECK(v.state().skipped.empty() && v.state().positions.size() == 2u);
}

// Live config (owner rule, D5): a core switching tam_rules -> fam_rules -> hold_ai takes each model at its next step
// with the same book and positions, and a hold_ai setting (plan_dollars, its default size) is used by the next step.
// AAA 50 @ 50.00 on 12/08 (tam_rules). 12/09 fam_rules: no stop order, so the 12/09 low 44.00 under the stop 45.00
// sells nothing (it would on tam_rules). 12/10 hold_ai (plan_dollars 2,000): the AI buys CCC with no size given,
// 2,000 / 20.00 = 100 shares; AAA is still held. Each step records the model it ran.
TEST(model_switch_keeps_the_book) {
  World w("hold_switch", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 50.60, 49.90, 50.10);
  w.src.bar("AAA", "2026-12-09", 48.00, 48.50, 44.00, 46.00);
  w.src.bar("AAA", "2026-12-10", 46.00, 47.00, 45.50, 46.50);
  w.src.bar("CCC", "2026-12-09", 20.00, 20.20, 19.90, 20.10);
  w.src.bar("CCC", "2026-12-10", 20.10, 20.20, 19.90, 20.00);
  J j;
  read_json(w.prod_root + "/cores/h/core.json", j);
  j["hold"]["stop_rule"] = "plan";   // the plan's stop (45.00): this test is about the model switch, not the stop
  w.write(j);
  w.day("2026-12-08");
  j["model"] = "fam_rules";
  w.write(j);
  w.day("2026-12-09");
  CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 50);
  j["model"] = "hold_ai";
  j["hold"]["plan_dollars"] = 2000;
  w.write(j);
  StubModel ai(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("CCC", 20.00, 18.00, {25.00}, J::object())})}});
  w.mgr->set_ai_model("h", &ai);
  w.day("2026-12-10");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-10 BUY 100@20.0 e"};
  CHECK(w.fills() == want);
  CHECK(w.book().state().positions.count("tam-AAA") && w.book().state().positions.count("ai-2026-12-10-CCC"));
  std::vector<std::string> models;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl"))
    if(r.value("type", "") == "open" || r.value("type", "") == "close") models.push_back(r["model"].get<std::string>());
  std::vector<std::string> mw = {"tam_rules", "tam_rules", "fam_rules", "fam_rules", "hold_ai", "hold_ai"};
  CHECK(models == mw);
  // and the rebuild runs each step with the model it recorded
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->set_ai_model("h", &ai);
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK(w.book().to_json() == live);
}

// ---- the golden comparison with the old OSA (F14): one recent day of the old OSA's main TAM book ----
// cpp/tests/fixtures/hold_tam_2026-12-11: read-only copies of the 6 plans the old OSA adopted at its 09:40 cycle on
// 12/11 (the plan book), their daily bars, the 5-minute bars the old OSA's market feed had that day (RKT and VRA only:
// the other 4 fall back to the daily rule) and the old OSA's entry orders and fills from its ledger.
//   symbol  the old OSA entry        osa_prod entry              why
//   RKT     168 @ 14.87           168 @ 14.87 (5m)      the same: entry_high 14.87 under the 09:35 close 15.365 + 1%
//   VRA     409 @ 6.11            409 @ 6.11 (5m)       the same: entry_high 6.11 under 6.21 + 1%
//   VRSK    12 @ 208.03           12 @ 208.03 (daily)   the same: entry_high under either price
//   AZN     13 @ 183.92           13 @ 183.92 (daily)   the same: entry_high 183.92 under either price
//   FBIN    52 @ 47.99            53 @ 47.04 (daily)    fallback: the 12/10 close 46.57 + 1% (the old OSA: entry_high)
//   ALC     33 @ 74.58            34 @ 72.93 (daily)    fallback: 72.21 + 1% (the old OSA: its 09:35 price 73.84 + 1%)
// Fills:
//   VRA     409, avg 6.0495       409 @ 6.11 (09:50 bar: low 6.10, open 6.215)   the old OSA's broker caps a fill at a
//           part of the bar's volume (184 @ 6.11 at 09:55, the rest later at 6.0495 avg); osa_prod's has no volume cap
//   RKT     none                  none (no 5-minute low under 14.87 after 09:45)
//   FBIN    52 @ 47.45            53 @ 47.04 (the daily low 46.56)                the fallback's lower limit
//   AZN     none                  13 @ 183.92 (the daily low 183.84 touches it)   the old OSA: a touch may miss
//   ALC     33 @ 73.74            none (the daily low 73.44 over the 72.93 limit) the fallback's lower limit
// So where the feed has the symbol, osa_prod's orders are the old OSA's exactly; the fallback symbols differ (the WARN count).
// osa_prod runs at the core's own plan_dollars (5,000, the old OSA's): the entry is entry_weight 0.5 of it while the core
// averages down (before 12/15 the one-entry rule bought the full plan_dollars, and this test ran at half of it).
TEST(golden_old_osa_tam_day) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// ---------------- HALT holds the hold cores' entries and average-down buys (follow-up of the outside review) -------
// The owner 2026-12-15 follow-up: `osa broker halt` stops TAM / FAM buys too, from the HALT's own time; stops,
// targets and exits still go.
// Daily bars: AAA 50 @ 50.00 on 12/08 (as tam_average_down_leg_fills_no_chase, the plan's stop 45.00, adds 48.00 /
// 46.00). HALT from 12/09 09:00: 12/09 places no average-down buy (the low 45.80 would have bought 27 @ 46.00 a2)
// and adopts no new plan (EEE); 12/10 the stop still sells all 50 @ 45.00: -250.00. A rebuild from steps.jsonl (no
// HALT set any more) gives the same book: the step records carry it.
TEST(halt_holds_hold_buys_and_keeps_the_exits) {
  World w("hold_halt", "tam_public", [](J &j) { j["hold"]["stop_rule"] = "plan"; });
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{55.00, 1.0 / 3}, {60.00, 0.5}, {70.00, 1.0}},
                      "2026-12-11T16:00:00-05:00", FAR, "", {{48.00, 0.25}, {46.00, 0.25}}));
  w.src.bar("AAA", "2026-12-07", 50.00, 50.80, 49.90, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 47.00, 47.10);
  w.src.bar("AAA", "2026-12-09", 47.20, 48.50, 45.80, 46.50);
  w.src.bar("AAA", "2026-12-10", 46.00, 46.20, 44.50, 44.80);
  w.day("2026-12-08");
  w.mgr->set_halt(AT("2026-12-09", 9, 0), "HALT is on (test)");
  w.src.add(plan_json("tam-EEE", "EEE", "2026-12-08T20:30:00-05:00", 10.00, 9.00, {{12.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("EEE", "2026-12-08", 10.00, 10.10, 9.90, 10.00);
  w.src.bar("EEE", "2026-12-09", 10.00, 10.10, 9.80, 10.00);
  w.day("2026-12-09");
  w.day("2026-12-10");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-10 SELL 50@45.0 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(-250.00));
  CHECK(!w.book().mine("tam-EEE"));
  CHECK(!w.journal("halt").empty());
  CHECK(w.core().status(AT("2026-12-10", 17, 0)).contains("halt"));
  int halted_steps = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl")) halted_steps += r.contains("halt") ? 1 : 0;
  CHECK_EQ(halted_steps, 4);   // 12/09 and 12/10, morning and evening
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK(w.book().to_json() == live);
}

// 5-minute bars, HALT from 12/08 10:00 (after the morning step at 09:40:20, so the day's orders were placed):
//   AAA: the 09:45 bar buys 50 @ 50.00 (before the HALT); its average-down leg 48.00 works from the 09:50 bar and the
//        10:00 bar (low 47.50) would buy it: cancelled before that bar (the first that ends after 10:00)
//   BBB: its entry 30.00 is reached only by the 10:30 bar: cancelled
// The same day without the HALT buys both (the control).
TEST(halt_from_its_own_time_on_5_minute_bars) {
  auto setup = [](MemSource &src) {
    src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{55.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR, "", {{48.00, 0.25}}));
    src.add(plan_json("tam-BBB", "BBB", ISS, 30.00, 27.00, {{33.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
    src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
    src.bar("AAA", "2026-12-08", 50.40, 50.50, 47.50, 48.00);
    src.flat5("AAA", "2026-12-08", 48.00);   // after 10:00 at the add level; the morning bars below
    src.bar5("AAA", "2026-12-08", 9, 30, 50.40, 50.50, 50.30, 50.40);
    src.bar5("AAA", "2026-12-08", 9, 35, 50.40, 50.50, 50.30, 50.40);
    src.bar5("AAA", "2026-12-08", 9, 40, 50.30, 50.30, 50.30, 50.30);
    src.bar5("AAA", "2026-12-08", 9, 45, 50.20, 50.30, 49.90, 50.10);
    src.bar5("AAA", "2026-12-08", 9, 50, 50.30, 50.30, 50.30, 50.30);
    src.bar5("AAA", "2026-12-08", 9, 55, 50.30, 50.30, 50.30, 50.30);
    src.bar5("AAA", "2026-12-08", 10, 0, 48.50, 48.60, 47.50, 48.00);
    src.bar("BBB", "2026-12-07", 30.20, 30.40, 30.10, 30.20);
    src.bar("BBB", "2026-12-08", 30.20, 30.40, 29.80, 30.10);
    src.flat5("BBB", "2026-12-08", 30.20);
    src.bar5("BBB", "2026-12-08", 10, 30, 30.10, 30.20, 29.80, 30.00);
  };
  World c("hold_halt5_ctl", "tam_public", [](J &j) { j["hold"]["stop_rule"] = "plan"; });
  setup(c.src);
  c.day("2026-12-08");
  auto has_fill = [](const std::vector<std::string> &f, const std::string &w) {
    for(const auto &x : f)
      if(x.find(w) != std::string::npos) return true;
    return false;
  };
  CHECK(has_fill(c.fills(), "BUY 50@50.0 e"));
  CHECK(has_fill(c.fills(), "@48.0 a1"));
  CHECK(has_fill(c.fills(), "@30.0 e"));
  World w("hold_halt5", "tam_public", [](J &j) { j["hold"]["stop_rule"] = "plan"; });
  setup(w.src);
  w.mgr->set_halt(AT("2026-12-08", 10, 0), "HALT is on (test)");
  w.day("2026-12-08");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e"};
  CHECK(w.fills() == want);
  std::vector<std::string> cancels = w.journal("cancel");
  CHECK(std::find(cancels.begin(), cancels.end(), "HALT: no entry or average-down buy") != cancels.end());
  CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 50);
}

// The SIP manager reads the HALT file every cycle and hands it to the hold cores (from the file's own time)
TEST(sip_manager_halt_reaches_the_hold_cores) {
  std::string prod_root = osa_test::scratch("hold_sipmgr_halt"), osa = osa_test::scratch("hold_sipmgr_halt_osa");
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_public/core.json", j);
  fs::create_directories(prod_root + "/cores/tam_public");
  std::ofstream(prod_root + "/cores/tam_public/core.json") << j.dump(2);
  std::string err;
  CHECK(set_halt(prod_root, "test", AT("2026-12-08", 9, 0), err));
  ManagerOptions o;
  o.prod_data = prod_root;
  o.osa_data = osa;
  o.repo = OSA_BUILD_REPO;
  o.run_jobs = false;
  SipManager m(o);
  MemSource src;
  aaa(src);
  m.hold().set_source("tam_public", &src);
  m.cycle(AT("2026-12-08", 9, 45));
  m.cycle(AT("2026-12-08", 16, 45));
  J st = m.status(AT("2026-12-08", 16, 45));
  CHECK_EQ(st["hold"]["tam_public"]["positions_open"].get<int>(), 0);   // without the HALT: 1 (sip_manager_runs_the_hold_steps)
  CHECK(st["hold"]["tam_public"].contains("halt"));
  CHECK_EQ(st["hold"]["tam_public"]["equity"].get<double>(), 50000.0);
}

// A142: a request with null or number text fields, or a huge share count, is answered with an error (moved to done/)
// and never throws: before, q.value("id", "") on a null aborted the manager, and the steps.jsonl rebuild again on
// every restart. A141: a hold_plan/1 target with "part": null is a whole part (1.0), and huge numbers are refused.
TEST(hold_bad_manual_request_and_null_plan_part_never_throw) {
  World w("hold_mnull", "tam_public", allow_manual);
  w.src.bar("MMM", "2026-12-07", 20.00, 20.20, 19.80, 20.00);
  w.day("2026-12-07");
  hold_request(w, "20261207T170000-0001", "2026-12-07T17:00:00", J{{"id", nullptr}, {"action", nullptr}, {"symbol", 7}});
  hold_request(w, "20261207T170000-0002", "2026-12-07T17:00:00",
               J{{"action", "buy"}, {"symbol", "MMM"}, {"shares", 1000000000000LL}, {"limit", 19.0}});
  hold_request(w, "20261207T170000-0003", "2026-12-07T17:00:00", J{{"action", "sell"}, {"symbol", nullptr}, {"note", nullptr}});
  w.mgr->cycle(AT("2026-12-07", 17, 5));
  CHECK_EQ(hold_answer(w, "20261207T170000-0001").value("status", ""), std::string("error"));
  CHECK_EQ(hold_answer(w, "20261207T170000-0002").value("status", ""), std::string("error"));
  CHECK_EQ(hold_answer(w, "20261207T170000-0003").value("status", ""), std::string("refused"));
  CHECK(manual_request_files(w.prod_root + "/cores/h").empty());
  CHECK(w.book().state().tickets.empty());
  w.restart();   // the rebuild from steps.jsonl replays the same requests without a throw
  w.mgr->cycle(AT("2026-12-07", 17, 10));
  CHECK(w.book().state().tickets.empty());
  J d{{"schema", "hold_plan/1"},
      {"plans", J::array({J{{"ticker", "AAA"}, {"buy", 50.0}, {"targets", J::array({J{{"price", 60.0}, {"part", nullptr}}})}}})}};
  CHECK_EQ(validate_hold_plan(d), std::string());
  std::vector<HoldPlan> plans = hold_ai_plans(d, D("2026-12-08"), AT("2026-12-08", 9, 40), "tam");
  CHECK(plans.size() == 1 && plans[0].targets.size() == 1 && plans[0].targets[0].part == 1.0);
  CHECK(hold_plan_error(J{{"ticker", "AAA"}, {"buy", 50.0}, {"shares", 1e30}}, D("2026-12-08")) != "");
  CHECK(hold_plan_error(J{{"ticker", "AAA"}, {"buy", 1e30}}, D("2026-12-08")) != "");
}


// A183: one hold core's exception is contained: a core whose source throws ("a", before "h" in name order) is
// noted as failed and retried; "h" still takes its morning and evening steps (before, the throw ended the whole
// hold cycle every cycle, so every hold core after it froze)
class ThrowSource : public HoldSource {
public:
  bool plans(std::vector<HoldPlan> &, std::string *) override { throw std::runtime_error("test: a broken plan book"); }
  bool bar(const std::string &, const cal::Date &, Bar &) override { throw std::runtime_error("test: a broken bar"); }
};
TEST(one_hold_cores_exception_does_not_stop_the_others) {
  World w("hold_contain", "tam_public");
  aaa(w);
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_public/core.json", j);
  j["name"] = "a";
  fs::create_directories(w.prod_root + "/cores/a");
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
  ThrowSource bad;
  w.restart();
  w.mgr->set_source("a", &bad);
  bool threw = false;
  try {
    w.day("2026-12-08");
  } catch(...) {
    threw = true;
  }
  CHECK(!threw);
  CHECK(w.mgr->failed().count("a") == 1);
  CHECK(w.mgr->failed().count("h") == 0);
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e"};
  CHECK(w.fills() == want);   // h traded as if "a" were not there
  CHECK(w.core().open_done(D("2026-12-08")));
}

// ---- A223: the hold_ai call never holds the manager (tam_ai / fam_ai) ----

namespace {
// a fake AI CLI on PATH (nothing real is called): every start is logged to `mark`; `body` is the rest of the script
// ($dec is the decision file the prompt names)
void fake_claude(const std::string &bin, const std::string &mark, const std::string &body) {
  atomic_write(bin + "/ai_cli", "#!/bin/sh\necho started >> \"" + mark + "\"\n"
                                "dec=$(printf '%s' \"$2\" | sed -n 's/.*Write your decision as JSON to \\(.*\\) and nothing else\\./\\1/p')\n" +
                                    body);
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
}
int starts(const std::string &mark) {
  std::string t;
  if(!read_text(mark, t)) return 0;
  return static_cast<int>(std::count(t.begin(), t.end(), '\n'));
}
double secs_of(std::chrono::steady_clock::time_point t0) {
  return std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
}
J ai_open(const std::string &prod_root, const std::string &day) {
  J out;
  for(const J &r : read_jsonl(prod_root + "/cores/ai/hold/steps.jsonl"))
    if(r.value("type", "") == "open" && r.value("day", "") == day) out = r;
  return out;
}
}  // namespace

// The rules hold core h (tam_public on the AAA plan) beside an AI hold core "ai" (the repo's tam_ai, enabled) whose
// the AI CLI is a fake on PATH, four days:
//   12/08 the AI CLI answers after 2 s: the 09:45 cycle starts it and returns at once (ai_start recorded); later cycles
//         only poll; the plan (AAA 10 @ 50.00) is adopted at the first cycle after the AI CLI ends (the step's own 09:40:20)
//   12/09 the AI CLI hangs and ignores SIGTERM: every cycle returns at once; at the evening cycle (past the close) the call
//         is stopped (its process group killed) and the step made with "error", no plan
//   12/10 the manager restarts while the AI CLI runs: the call is "lost" and never asked again that day (one start)
//   12/11 the AI CLI exits 1 without a decision; 12/14 it writes bad JSON; 12/15 a malformed hold_plan/1 ("rejected")
// Every cycle is quick; h's fills and book are byte for byte those of h alone; a rebuild of the AI book from
// steps.jsonl makes no call and gives the same book.
TEST(hold_ai_claude_call_is_polled_and_never_changes_the_rules_hold_core) {
  World base("hold_aia_base", "tam_public");
  aaa(base);
  base.src.bar("AAA", "2026-12-14", 50.00, 50.50, 49.50, 50.00);
  base.src.bar("AAA", "2026-12-15", 50.00, 50.50, 49.50, 50.00);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"}) base.day(d);

  World w("hold_aia", "tam_public");
  aaa(w);
  w.src.bar("AAA", "2026-12-14", 50.00, 50.50, 49.50, 50.00);
  w.src.bar("AAA", "2026-12-15", 50.00, 50.50, 49.50, 50.00);
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_ai/core.json", j);
  regular_day(j);
  j["name"] = "ai";
  j["enabled"] = true;
  fs::create_directories(w.prod_root + "/cores/ai");
  std::ofstream(w.prod_root + "/cores/ai/core.json") << j.dump(2);
  std::string bin = osa_test::scratch("hold_aia_bin"), mark = bin + "/starts";
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  auto model = std::make_unique<CliModel>("test-model", 300);
  model->set_kill_grace_sec(1);
  auto attach = [&]() {
    w.mgr->set_source("ai", &w.src);
    w.mgr->set_ai_model("ai", model.get());
  };
  w.restart();
  attach();
  double slowest = 0;
  auto cycle = [&](const char *d, int hh, int mm) {
    auto t0 = std::chrono::steady_clock::now();
    w.mgr->cycle(AT(d, hh, mm));
    slowest = std::max(slowest, secs_of(t0));
  };
  auto running = [&]() { return w.mgr->cores().at("ai")->ai_running(); };
  // 12/08: answers only once the test lets it (the file go): a cycle that waited on the AI CLI would never return, so
  // the checks below do not depend on how fast the machine is (a 2 s answer and a 1.5 s bound failed under load)
  std::string go = bin + "/go";
  fake_claude(bin, mark,
              "while [ ! -e '" + go + "' ]; do sleep 0.1; done\nprintf '%s' '{\"schema\": \"hold_plan/1\", \"plans\": [{\"ticker\": \"AAA\", \"buy\": 50.25, \"stop\": 45.0, "
              "\"shares\": 10, \"setup\": \"t\", \"reason\": \"t\"}]}' > \"$dec\"\necho '{\"total_cost_usd\": 0.25}'\n");
  cycle("2026-12-08", 9, 45);
  CHECK(running());
  CHECK(w.core().open_done(D("2026-12-08")));   // the rules core made its step in the same cycle
  CHECK(!w.mgr->cores().at("ai")->open_done(D("2026-12-08")));
  cycle("2026-12-08", 9, 46);   // a poll while the AI CLI still waits: returns, still running
  CHECK(running());
  std::ofstream(go) << "go\n";
  int mm = 47;
  while(running() && mm < 59) {
    cycle("2026-12-08", 9, mm++);
    if(running()) std::this_thread::sleep_for(std::chrono::milliseconds(mm < 52 ? 500 : 4000));
  }
  CHECK(!running());
  J o = ai_open(w.prod_root, "2026-12-08");
  CHECK(o.is_object() && o["ai"]["result"] == "ok" && o["now"].get<Ts>() == AT("2026-12-08", 9, mm - 1));   // when the call ended (A467), not 09:40
  CHECK(std::fabs(o["ai"].value("cost_usd", 0.0) - 0.25) < 1e-9);
  cycle("2026-12-08", 16, 45);
  const HoldBook &ab = w.mgr->cores().at("ai")->book();
  CHECK_EQ(ab.state().cash, px(50000.00 - 502.00));   // AAA 10 at 12/08's close 50.20: on a daily bar a later order has no other price
  // 12/09: hangs, ignores SIGTERM
  fake_claude(bin, mark, "trap '' TERM\nwhile :; do sleep 1; done\n");
  int before9 = starts(mark);
  cycle("2026-12-09", 9, 45);
  CHECK(running());
  for(int i = 46; i < 50; i++) cycle("2026-12-09", 9, i);
  CHECK(running());
  // A233: the fake has logged its start before the close kills it (a quick machine reached the close's SIGKILL
  // before the script's first line, and the start count below came up one short)
  for(int i = 0; i < 600 && starts(mark) == before9; i++) std::this_thread::sleep_for(std::chrono::milliseconds(100));
  cycle("2026-12-09", 16, 45);
  CHECK(!running());
  o = ai_open(w.prod_root, "2026-12-09");
  CHECK(o.is_object() && o["ai"]["result"] == "error" && o["ai"]["why"] == "the AI call was still running at the close: stopped");
  CHECK(o["ai"].value("cost_estimated", false));
  // 12/10: the manager restarts while the AI CLI runs: lost, not asked again
  fake_claude(bin, mark, "exec sleep 60\n");
  int before = starts(mark);
  cycle("2026-12-10", 9, 45);
  CHECK(running());
  for(int i = 0; i < 600 && starts(mark) == before; i++) std::this_thread::sleep_for(std::chrono::milliseconds(100));
  model->abandon();   // the old process is gone with its child
  model = std::make_unique<CliModel>("test-model", 300);
  w.restart();
  attach();
  cycle("2026-12-10", 9, 46);
  cycle("2026-12-10", 9, 47);
  CHECK(!running());
  CHECK_EQ(starts(mark), before + 1);
  o = ai_open(w.prod_root, "2026-12-10");
  CHECK(o.is_object() && o["ai"]["result"] == "lost");
  cycle("2026-12-10", 16, 45);
  // 12/11, 12/14, 12/15: exit 1, bad JSON, a malformed plan
  struct Bad {
    const char *day, *body, *result;
  };
  for(const Bad &b : {Bad{"2026-12-11", "exit 1\n", "error"}, Bad{"2026-12-14", "printf 'not json {' > \"$dec\"\n", "error"},
                      Bad{"2026-12-15",
                          "printf '%s' '{\"schema\": \"hold_plan/1\", \"plans\": \"none\"}' > \"$dec\"\n",
                          "rejected"}}) {
    fake_claude(bin, mark, b.body);
    cycle(b.day, 9, 45);
    for(int i = 46; running() && i < 59; i++) {
      std::this_thread::sleep_for(std::chrono::milliseconds(i < 52 ? 300 : 4000));
      cycle(b.day, 9, i);
    }
    CHECK(!running());
    o = ai_open(w.prod_root, b.day);
    CHECK(o.is_object() && o["ai"]["result"] == b.result);
    cycle(b.day, 16, 45);
  }
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  // no cycle waited on the AI CLI: the 12/08 call waits for the test (checked above, a waiting cycle would never return);
  // the hang and the 60 s call would hold a waiting cycle for the 300 s limit. The bound is a backstop well under
  // those (the close's stop takes the 1 s kill grace), wide enough for a loaded machine.
  CHECK(slowest < 15.0);
  // the rules core: the same fills and book as alone
  CHECK(w.fills() == base.fills());
  CHECK(w.book().to_json() == base.book().to_json());
  CHECK_EQ(starts(mark), 6);   // one call a day, the restart's day included
  // the AI book rebuilt from steps.jsonl: no call, the same book
  J live = w.mgr->cores().at("ai")->book().to_json();
  fs::remove(w.prod_root + "/cores/ai/hold/book.json");
  model = std::make_unique<CliModel>("test-model", 300);
  w.restart();
  attach();
  w.mgr->cycle(AT("2026-12-15", 17, 0));
  CHECK(w.mgr->cores().at("ai")->book().to_json() == live);
  CHECK_EQ(starts(mark), 6);
}

// A233: the AI hold core's call window. A core enabled (or first cycled) after the day's last start time (the close
// less ai.timeout_sec) starts no call that day: the step is made "skipped" (not "error"), no process, no ai_start,
// no cost against the cap, no AI error note; the next trading day calls as usual. A first cycle mid-session before
// that time still calls. No step on a weekend or a holiday. The AI CLI is a fake on PATH that answers only once the
// test creates the file go (A232: no assertion depends on the machine's speed).
//   12/08 first cycle 16:36 (after the close): skipped          12/09 first cycle 15:56 (latest start 15:55): skipped
//   12/10 first cycle 14:00: the call runs, its step is made    12/11 09:45: the next day calls normally
//   12/12 (Saturday), 12/25 (Christmas): nothing                12/24 (closes 13:00) first cycle 12:56: skipped
// A rebuild of the book from steps.jsonl makes no call and gives the same book.
TEST(hold_ai_late_enable_skips_the_days_call) {
  World w("hold_ai_late", "tam_public");
  aaa(w);
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_ai/core.json", j);
  regular_day(j);
  j["name"] = "ai";
  j["enabled"] = true;   // as ops turning it on: the manager sees it first at the cycle below
  CHECK_EQ(j["ai"]["timeout_sec"].get<int>(), 300);
  fs::create_directories(w.prod_root + "/cores/ai");
  std::ofstream(w.prod_root + "/cores/ai/core.json") << j.dump(2);
  std::string bin = osa_test::scratch("hold_ai_late_bin"), mark = bin + "/starts", go = bin + "/go";
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  fake_claude(bin, mark,
              "while [ ! -e '" + go + "' ]; do sleep 0.1; done\nprintf '%s' '{\"schema\": \"hold_plan/1\", \"plans\": []}' > \"$dec\"\n"
              "echo '{\"total_cost_usd\": 0.25}'\n");
  auto model = std::make_unique<CliModel>("test-model", 300);
  model->set_kill_grace_sec(1);
  auto attach = [&]() {
    w.mgr->set_source("ai", &w.src);
    w.mgr->set_ai_model("ai", model.get());
  };
  w.restart();
  attach();
  auto running = [&]() { return w.mgr->cores().at("ai")->ai_running(); };
  auto ai = [&]() -> const HoldCore & { return *w.mgr->cores().at("ai"); };
  auto ai_starts = [&]() {
    int n = 0;
    for(const J &r : read_jsonl(w.prod_root + "/cores/ai/hold/steps.jsonl"))
      if(r.value("type", "") == "ai_start") n++;
    return n;
  };
  auto noted = [](const std::vector<std::string> &notes, const std::string &what) {
    for(const std::string &n : notes)
      if(n.find(what) != std::string::npos) return true;
    return false;
  };
  auto skipped_on = [&](const char *d, int hh, int mm, const char *ends) {
    std::vector<std::string> notes = w.mgr->cycle(AT(d, hh, mm));
    CHECK(!running());
    CHECK(ai().open_done(D(d)));   // the step is made (the held positions keep their stops), without a call
    J o = ai_open(w.prod_root, d);
    CHECK(o.is_object() && o["ai"]["result"] == "skipped");
    CHECK(o["ai"].value("why", std::string()).find("call window ended at " + std::string(ends) + " ET") != std::string::npos);
    CHECK_EQ(o["ai"].value("cost_usd", -1.0), 0.0);
    CHECK(!o["ai"].contains("cost_estimated"));
    CHECK(noted(notes, "ai: hold morning " + std::string(d)) && noted(notes, "AI skipped"));
    CHECK(!noted(notes, "AI error") && !noted(notes, "AI call started"));
    CHECK_EQ(ai().book().state().ai_cost, 0.0);   // nothing against the cap
    CHECK(!fs::exists(w.prod_root + "/cores/ai/hold/ai/" + std::string(d)));   // not even a context file
  };
  // 12/08 after the close
  skipped_on("2026-12-08", 16, 36, "15:55");
  w.mgr->cycle(AT("2026-12-08", 16, 45));
  CHECK(ai().close_done(D("2026-12-08")));
  // 12/09 the first cycle one minute past the last start
  skipped_on("2026-12-09", 15, 56, "15:55");
  w.mgr->cycle(AT("2026-12-09", 16, 45));
  CHECK_EQ(starts(mark), 0);
  CHECK_EQ(ai_starts(), 0);
  CHECK(!fs::exists(w.prod_root + "/var/alerts.jsonl") || read_jsonl(w.prod_root + "/var/alerts.jsonl").empty());
  // 12/10 the first cycle mid-session, before the last start: the call runs (the step is made when it ends)
  w.mgr->cycle(AT("2026-12-10", 14, 0));
  CHECK(running());
  CHECK_EQ(ai_starts(), 1);
  CHECK(!ai().open_done(D("2026-12-10")));
  std::ofstream(go) << "go\n";
  for(int mm = 1; running() && mm < 59; mm++) {
    w.mgr->cycle(AT("2026-12-10", 14, mm));
    if(running()) std::this_thread::sleep_for(std::chrono::milliseconds(300));
  }
  CHECK(!running());
  J o = ai_open(w.prod_root, "2026-12-10");
  CHECK(o.is_object() && o["ai"]["result"] == "ok" && o["now"].get<Ts>() > AT("2026-12-10", 14, 0));
  CHECK(std::fabs(o["ai"].value("cost_usd", 0.0) - 0.25) < 1e-9);
  w.mgr->cycle(AT("2026-12-10", 16, 45));
  // 12/11 the next day: the morning call as usual
  w.mgr->cycle(AT("2026-12-11", 9, 45));
  for(int mm = 46; running() && mm < 59; mm++) {
    std::this_thread::sleep_for(std::chrono::milliseconds(300));
    w.mgr->cycle(AT("2026-12-11", 9, mm));
  }
  CHECK(!running());
  o = ai_open(w.prod_root, "2026-12-11");
  CHECK(o.is_object() && o["ai"]["result"] == "ok");
  w.mgr->cycle(AT("2026-12-11", 16, 45));
  CHECK_EQ(starts(mark), 2);
  // a weekend day and a holiday: no step, no call
  size_t n = read_jsonl(w.prod_root + "/cores/ai/hold/steps.jsonl").size();
  for(const char *d : {"2026-12-12", "2026-12-25"}) {
    w.mgr->cycle(AT(d, 9, 45));
    w.mgr->cycle(AT(d, 16, 45));
    CHECK(!running());
  }
  CHECK_EQ(read_jsonl(w.prod_root + "/cores/ai/hold/steps.jsonl").size(), n);
  CHECK_EQ(starts(mark), 2);
  // 12/24 closes at 13:00: the last start is 12:55
  skipped_on("2026-12-24", 12, 56, "12:55");
  w.mgr->cycle(AT("2026-12-24", 13, 45));
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  CHECK_EQ(starts(mark), 2);
  CHECK_EQ(ai_starts(), 2);
  // the book rebuilt from steps.jsonl: no call, the same book
  J live = ai().book().to_json();
  fs::remove(w.prod_root + "/cores/ai/hold/book.json");
  model = std::make_unique<CliModel>("test-model", 300);
  w.restart();
  attach();
  w.mgr->cycle(AT("2026-12-24", 17, 0));
  CHECK(ai().book().to_json() == live);
  CHECK_EQ(starts(mark), 2);
}

// A223 clean start: the repo's tam_ai and fam_ai start with an empty book (their virtual_cash, no position, no
// plan, no step, no AI cost), whatever the old OSA's or another core's books hold; nothing is seeded (no osa_core, so
// `osa ai memory seed` has no the old OSA core to read either). The same AI backend and daily cost cap as ai_trader,
// and one AI call a day (ai.memory false: no evening review).
TEST(ai_hold_cores_start_clean) {
  J ca;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", ca));
  for(const char *c : {"tam_ai", "fam_ai"}) {
    J j;
    CHECK(read_json(std::string(OSA_BUILD_REPO) + "/cores/" + c + "/core.json", j));
    CHECK(j["model"] == "hold_ai" && j["run_mode"] == "virtual" && j["osa_core"] == "");
    CHECK(j["hold"]["book"] == (std::string(c) == "tam_ai" ? "tam" : "fam"));
    CHECK(j["ai"]["backend"] == ca["ai"]["backend"] && j["ai"]["model"] == ca["ai"]["model"]);
    CHECK(j["ai"]["max_cost_usd_per_day"] == ca["ai"]["max_cost_usd_per_day"]);
    CHECK(j["ai"]["memory"] == false);
    World w(std::string("hold_clean_") + c, c);
    w.restart();
    w.mgr->cycle(AT("2026-12-08", 9, 0));   // before the morning step: loaded, nothing done
    const HoldBook &b = w.book();
    CHECK_EQ(b.state().cash, px(j["hold"]["virtual_cash"].get<double>()));
    CHECK(b.state().positions.empty() && b.state().closed.empty() && b.state().tickets.empty());
    CHECK_EQ(b.state().steps, 0);
    CHECK_EQ(b.state().ai_cost, 0.0);
    CHECK_EQ(b.equity(), px(j["hold"]["virtual_cash"].get<double>()));
    CHECK(read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl").empty());
  }
}

// ---- stock splits (A433). SSS: entry 100.00, stop 90.00, targets 110 (1/3), 120 (1/2), 130; bought 12/08, 2,500 /
// 100.00 = 25 shares, cost 2,500, cash 47,500; the last close of before the split 104.00 (12/09).
namespace {
void sss(MemSource &src) {
  src.add(plan_json("tam-SSS", "SSS", ISS, 100.00, 90.00, {{110.00, 1.0 / 3}, {120.00, 0.5}, {130.00, 1.0}},
                    "2026-12-11T16:00:00-05:00", FAR));
  src.bar("SSS", "2026-12-07", 101.00, 101.50, 100.50, 101.00);
  src.bar("SSS", "2026-12-08", 101.00, 102.00, 99.00, 101.00);
  src.bar("SSS", "2026-12-09", 102.00, 105.00, 101.00, 104.00);
}
void plan_stop(J &j) { j["hold"]["stop_rule"] = "plan"; }
}  // namespace

// 4 for 1 on 12/10: 100 shares, cost 2,500 as before (25.00 a share), stop 22.50, targets 27.50 / 30.00 / 32.50. The
// 12/09 bar is still at the old scale (104.00): the mark is 26.00. 12/10 trades 26.00 to 27.60: the old stop of 90.00
// would have sold everything at 26.00; instead Sell 1 sells round(100 / 3) = 33 @ 27.50 = 907.50, the cost of 33 = 825:
// +82.50. Cash 48,407.50; 67 x 27.20 = 1,822.40: equity 50,229.90. The next days change nothing more (applied once),
// also after a restart and after a rebuild from steps.jsonl.
TEST(a433_a_forward_split_keeps_the_position) {
  World w("hold_split_fwd", "tam_public", plan_stop);
  sss(w.src);
  w.src.bar("SSS", "2026-12-10", 26.00, 27.60, 25.80, 27.20);
  w.src.bar("SSS", "2026-12-11", 27.20, 27.40, 26.80, 27.00);
  w.src.split_list = {Split{"SSS", "2026-12-10", 4, 1}, Split{"ZZZ", "2026-12-10", 2, 1}};
  w.day("2026-12-08");
  w.day("2026-12-09");
  CHECK_EQ(w.equity(), px(47500.00 + 25 * 104.00));
  CHECK_EQ(w.book().state().positions.at("tam-SSS").shares, 25);
  w.mgr->cycle(AT("2026-12-10", 9, 45));
  {
    const HoldPosition &p = w.book().state().positions.at("tam-SSS");
    CHECK_EQ(p.shares, 100);
    CHECK_EQ(p.bought, 100);
    CHECK_EQ(p.cost, px(2500.00));
    CHECK_EQ(p.stop, px(22.50));
    CHECK_EQ(p.plan.targets[0].price, px(27.50));
    CHECK_EQ(w.book().mark_of("SSS"), px(26.00));
    CHECK_EQ(w.equity(), px(50100.00));   // the split itself makes and loses nothing
  }
  w.mgr->cycle(AT("2026-12-10", 16, 45));
  std::vector<std::string> want = {"2026-12-08 BUY 25@100.0 e", "2026-12-10 SELL 33@27.5 t1"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(82.50));
  CHECK_EQ(w.equity(), px(50229.90));
  w.restart();
  w.day("2026-12-11");
  CHECK_EQ(w.book().state().positions.at("tam-SSS").shares, 67);
  CHECK_EQ(w.journal("split").size(), 1u);
  std::string before = w.book().to_json().dump();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-11", 17, 0));
  CHECK_EQ(w.book().to_json().dump(), before);
}

// 1 for 10 on 12/10: 25 shares are 2.5: 2 shares and half a share in cash at the new price, 0.5 x 1,040 = 520, its cost
// 2,500 x 0.5 / 2.5 = 500: +20. Stop 900. The provider has already adjusted the 12/09 bar (1,040.00): taken as it is.
TEST(a433_a_reverse_split_pays_the_fraction_in_cash) {
  World w("hold_split_rev", "tam_public", plan_stop);
  sss(w.src);
  w.src.split_list = {Split{"SSS", "2026-12-10", 1, 10}};
  w.day("2026-12-08");
  w.day("2026-12-09");
  w.src.bar("SSS", "2026-12-09", 1020.00, 1050.00, 1010.00, 1040.00);
  w.src.bar("SSS", "2026-12-10", 1040.00, 1050.00, 1000.00, 1010.00);
  w.day("2026-12-10");
  const HoldPosition &p = w.book().state().positions.at("tam-SSS");
  CHECK_EQ(p.shares, 2);
  CHECK_EQ(p.cost, px(2000.00));
  CHECK_EQ(p.realized, px(20.00));
  CHECK_EQ(p.stop, px(900.00));
  CHECK_EQ(w.book().state().cash, px(48020.00));
  CHECK_EQ(w.equity(), px(50040.00));   // 48,020 + 2 x 1,010
}

// A plan not bought yet: issued before the ex date (12/08, 4 for 1), it buys at the new scale, 2,500 / 25.00 = 100
// shares; the plan run's own copy, already at the new scale ("splits"), is not divided again.
TEST(a433_a_waiting_plan_takes_the_split_once) {
  for(bool carried : {false, true}) {
    World w(std::string("hold_split_wait") + (carried ? "1" : "0"), "tam_public", plan_stop);
    double k = carried ? 0.25 : 1;
    J p = plan_json("tam-SSS", "SSS", ISS, 100.00 * k, 90.00 * k, {{110.00 * k, 1.0}}, "2026-12-11T16:00:00-05:00", FAR);
    if(carried) p["splits"] = J::array({"2026-12-08"});
    w.src.add(p);
    w.src.bar("SSS", "2026-12-07", 101.00, 101.50, 100.50, 101.00);
    if(carried) w.src.bar("SSS", "2026-12-07", 25.25, 25.40, 25.10, 25.25);
    w.src.bar("SSS", "2026-12-08", 25.20, 25.50, 24.80, 25.30);
    w.src.split_list = {Split{"SSS", "2026-12-08", 4, 1}};
    w.day("2026-12-08");
    std::vector<std::string> want = {"2026-12-08 BUY 100@25.0 e"};
    CHECK(w.fills() == want);
    CHECK_EQ(w.book().state().positions.at("tam-SSS").stop, px(22.50));
  }
}

TEST(a433_the_splits_file_refuses_bad_rows) {
  std::string d = osa_test::scratch("splits_file"), why;
  std::vector<Split> s;
  CHECK(!load_splits(d + "/none.json", s, &why) && s.empty() && !why.empty());
  atomic_write(d + "/s.json", R"({"schema": "splits/1", "splits": [
    {"symbol": "B", "ex_date": "2026-12-11", "new_rate": 1, "old_rate": 10}, {"symbol": "A", "ex_date": "2026-12-10", "new_rate": 3, "old_rate": 2},
    {"symbol": "A", "ex_date": "2026-12-10", "new_rate": 3, "old_rate": 2}, {"symbol": "C", "ex_date": "2026-12-10", "new_rate": 0, "old_rate": 2},
    {"symbol": "D", "ex_date": null, "new_rate": 2, "old_rate": 1}, {"symbol": "E", "ex_date": "2026-12-10", "new_rate": 1, "old_rate": 1}]})");
  CHECK(load_splits(d + "/s.json", s, &why));
  CHECK(s.size() == 2 && s[0].symbol == "A" && s[1].symbol == "B");
  double frac = 0;
  CHECK_EQ(split_qty(33, s[0], &frac), 49);
  CHECK(std::fabs(frac - 0.5) < 1e-9);
  CHECK_EQ(split_qty(30, s[0], &frac), 45);
  CHECK_EQ(frac, 0.0);
  atomic_write(d + "/t.json", R"({"splits": []})");
  CHECK(!load_splits(d + "/t.json", s, &why));
}

// A436: the owner's sell limit is kept: offered at 52.00 each day (not sold at the 12/09 open 51.00), the stop works
// meanwhile, and a later plain sell takes over. A rebuild gives the same book.
TEST(a436_a_limit_sale_waits_for_its_limit) {
  World w("hold_limit_sale", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 49.00, 49.50);
  w.src.bar("AAA", "2026-12-09", 51.00, 51.50, 50.00, 51.20);
  w.src.bar("AAA", "2026-12-10", 51.00, 52.40, 50.80, 52.10);
  w.day("2026-12-08");
  J q{{"schema", "manual_order/1"}, {"id", "20261208T170000-0001"}, {"core", "h"}, {"created", "2026-12-08T17:00:00"},
      {"symbol", "AAA"}, {"action", "sell"}, {"limit", 52.0}};
  atomic_write(w.prod_root + "/cores/h/manual/requests/20261208T170000-0001.json", q.dump());
  w.mgr->cycle(AT("2026-12-08", 17, 5));
  w.mgr->cycle(AT("2026-12-09", 9, 45));
  CHECK_EQ(w.book().open_orders("AAA").size(), 2u);   // the limit and the stop
  w.mgr->cycle(AT("2026-12-09", 16, 45));
  CHECK_EQ(w.book().state().positions.at("tam-AAA").shares, 50);
  w.day("2026-12-10");
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-10 SELL 50@52.0 x"};
  CHECK(w.fills() == want);
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK(w.book().to_json() == live);
}

// A436: the manager is down from 12/08 noon to 12/09 02:00: 12/08's orders are filled on 12/08's own bars, before 12/09's
// morning step. Before, the day's fills and stops were lost
TEST(a436_a_missed_evening_step_runs_late) {
  World w("hold_missed", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 49.00, 49.50);
  w.mgr->cycle(AT("2026-12-08", 9, 45));
  w.restart();
  w.mgr->cycle(AT("2026-12-09", 2, 0));
  CHECK_EQ(w.book().state().last_close, std::string("2026-12-08"));
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e"};
  CHECK(w.fills() == want);
  const long long steps = w.book().state().steps;
  w.mgr->cycle(AT("2026-12-09", 2, 1));
  CHECK_EQ(w.book().state().steps, steps);
}

// A436: a held stock with no price bar for the day is said (the manager raises one alert a day)
TEST(a436_no_price_bars_is_said) {
  World w("hold_nobar", "tam_public");
  aaa(w);
  w.src.add(plan_json("tam-BBB", "BBB", ISS, 20.00, 18.00, {{25.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("BBB", "2026-12-07", 20.00, 20.20, 19.90, 20.00);
  w.day("2026-12-08");
  w.mgr->cycle(AT("2026-12-08", 16, 46));
  CHECK(w.mgr->warnings().count("h") && w.mgr->warnings().at("h").second.find("for BBB:") != std::string::npos);
  w.src.bar("BBB", "2026-12-09", 20.00, 20.20, 19.90, 20.00);
  w.day("2026-12-09");
  w.mgr->cycle(AT("2026-12-09", 16, 46));
  CHECK(!w.mgr->warnings().count("h"));
}

// A439: 50 AAA bought 12/08; a dividend of 0.40 with ex date 12/09 pays 50 x 0.40 = 20.00 once, and counts in the
// result; the one of 12/08 (bought that day: too late) pays nothing. A rebuild gives the same book.
TEST(a439_a_dividend_is_paid_once) {
  World w("hold_dividend", "tam_public");
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  for(const char *d : {"2026-12-07", "2026-12-08", "2026-12-09", "2026-12-10"}) w.src.bar("AAA", d, 50.00, 50.50, 49.00, 50.00);
  w.src.dividend_list = {{"AAA", "2026-12-08", 0.30}, {"AAA", "2026-12-09", 0.40}, {"ZZZ", "2026-12-09", 1.0}};
  w.day("2026-12-08");
  const Money cash = w.book().state().cash;
  w.day("2026-12-09");
  w.day("2026-12-10");
  CHECK_EQ(w.book().state().cash, cash + px(20.00));
  CHECK_EQ(w.book().realized(), px(20.00));
  CHECK_EQ(w.journal("dividend").size(), 1u);
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.src.dividend_list.clear();
  w.restart();
  w.mgr->cycle(AT("2026-12-10", 17, 0));
  CHECK(w.book().to_json() == live);
}

// A435: the evening step takes the fill rules of etc/virtual_fills.json and keeps them in its record, so a rebuild
// gives the same fills after the file is gone. AAA's limit 50.00 is only touched on 12/08 and traded through on 12/09.
TEST(a435_hold_fills_by_the_steps_own_rules) {
  World w("hold_fills", "tam_public");
  fs::create_directories(w.prod_root + "/etc");
  std::ofstream(w.prod_root + "/etc/virtual_fills.json") << R"({"changes": [{"since": "2026-12-01 00:00", "mode": "realistic"}]})";
  w.src.add(plan_json("tam-AAA", "AAA", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("AAA", "2026-12-08", 50.50, 51.00, 50.00, 50.40);
  w.src.bar("AAA", "2026-12-09", 50.50, 51.00, 49.00, 49.50);
  w.day("2026-12-08");
  CHECK(w.fills().empty());
  w.day("2026-12-09");
  std::vector<std::string> want = {"2026-12-09 BUY 50@50.0 e"};
  CHECK(w.fills() == want);
  J live = w.book().to_json();
  fs::remove(w.prod_root + "/etc/virtual_fills.json");
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(AT("2026-12-09", 17, 0));
  CHECK(w.book().to_json() == live);
}

// ---- A467: the day in steps ----

// a manager cycle every 5 minutes, 2 minutes after each bar's end (every symbol has its bar by then)
void through(World &w, const char *d, int h1, int m1, int h2, int m2) {
  for(int m = h1 * 60 + m1; m <= h2 * 60 + m2; m += 5) w.mgr->cycle(cal::from_et(D(d), m, 120));
}
// the kinds of steps.jsonl, in order ("intraday+" is one with a trading pass)
std::vector<std::string> steps_of(const World &w, const char *day) {
  std::vector<std::string> v;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/steps.jsonl"))
    if(r.value("day", "") == day) v.push_back(r.value("type", "") + (r.value("trade", false) ? "+" : ""));
  return v;
}
void same_after_rebuild(World &w, Ts at) {
  J live = w.book().to_json();
  std::vector<J> log = read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl");
  fs::remove(w.prod_root + "/cores/h/hold/book.json");
  w.restart();
  w.mgr->cycle(at);
  CHECK(w.book().to_json() == live);
  CHECK(read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl") == log);
}

// One TAM day read as it happens. JJJ: entry 50.00 (50 shares), stop 45.00, targets 52.00 (half) and 60.00. 12/08:
//   the 09:50 bar's low 49.90 buys 50 @ 50.00; the targets work from the next bar, the entry's own day (they waited for
//   the next morning before): the 11:00 bar's high 52.30 sells 25 @ 52.00 (+50.00), known at 11:07, not at 16:40.
//   The stop goes to 50.03; the 13:00 bar (open 49.60) sells the last 25 @ 49.60 (-10.00).
TEST(a467_targets_and_stops_work_on_the_entry_day) {
  World w("hold_day", "tam_public");
  w.src.add(plan_json("tam-JJJ", "JJJ", ISS, 50.00, 45.00, {{52.00, 0.5}, {60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("JJJ", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.flat5("JJJ", "2026-12-08", 50.30);
  w.src.bar5("JJJ", "2026-12-08", 9, 50, 50.20, 50.30, 49.90, 50.10);
  w.src.bar5("JJJ", "2026-12-08", 11, 0, 51.00, 52.30, 50.90, 52.10);
  w.src.bar5("JJJ", "2026-12-08", 13, 0, 49.60, 49.70, 49.40, 49.50);
  through(w, "2026-12-08", 9, 30, 9, 50);
  CHECK(w.fills().empty());
  through(w, "2026-12-08", 9, 55, 9, 55);
  CHECK(w.fills() == std::vector<std::string>{"2026-12-08 BUY 50@50.0 e"});
  through(w, "2026-12-08", 10, 0, 11, 0);
  CHECK_EQ(w.fills().size(), 1u);
  through(w, "2026-12-08", 11, 5, 11, 5);
  CHECK_EQ(w.fills().size(), 2u);
  same_after_rebuild(w, cal::from_et(D("2026-12-08"), 667, 150));   // a restart in the middle of the day
  through(w, "2026-12-08", 11, 10, 13, 5);
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-08 SELL 25@52.0 t1", "2026-12-08 SELL 25@49.6 sl"};
  CHECK(w.fills() == want);
  CHECK_EQ(w.book().realized(), px(40.00));
  through(w, "2026-12-08", 13, 10, 16, 45);
  CHECK(w.fills() == want);
  CHECK_EQ(w.equity(), px(50040.00));
  std::vector<std::string> st = steps_of(w, "2026-12-08");
  CHECK(st.size() > 20 && st.front() == "start" && st.back() == "close");
  CHECK_EQ(std::count(st.begin(), st.end(), "open"), 1);
  CHECK_EQ(std::count(st.begin(), st.end(), "close"), 1);
  same_after_rebuild(w, AT("2026-12-08", 17, 0));
}

// TAM reads the plan book every 15 minutes. KKK is held from 12/08 (50 @ 50.00). 12/09: at 11:00 the model drops KKK
// and issues LLL (entry 20.00, half of 5,000 = 125 shares). The 11:05 pass (11:05:20, run at 11:07) sells KKK at the
// 11:10 bar's open 49.00 (-50.00) and buys LLL on the 11:10 bar (low 19.80) @ 20.00: that day, not the next morning.
TEST(a467_tam_reads_the_plan_book_every_15_minutes) {
  World w("hold_pass", "tam_public");
  w.src.add(plan_json("tam-KKK", "KKK", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("KKK", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("KKK", "2026-12-08", 50.50, 50.60, 49.90, 50.10);
  w.src.bar("LLL", "2026-12-08", 20.10, 20.20, 20.00, 20.10);
  w.day("2026-12-08");
  CHECK_EQ(w.book().state().positions.at("tam-KKK").shares, 50);
  w.src.flat5("KKK", "2026-12-09", 49.00);
  w.src.flat5("LLL", "2026-12-09", 20.10);
  w.src.bar5("LLL", "2026-12-09", 11, 10, 20.10, 20.10, 19.80, 20.05);
  through(w, "2026-12-09", 9, 30, 10, 55);
  w.src.list.clear();
  w.src.add(plan_json("tam-LLL", "LLL", "2026-12-09T11:00:00-05:00", 20.00, 18.00, {{25.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  through(w, "2026-12-09", 11, 0, 11, 0);
  CHECK(!w.book().state().positions.count("tam-LLL"));
  through(w, "2026-12-09", 11, 5, 11, 15);
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@49.0 x", "2026-12-09 BUY 125@20.0 e"};
  CHECK(w.fills() == want);
  CHECK(w.journal("exit") == std::vector<std::string>{"the plan is gone from the model book"});
  through(w, "2026-12-09", 11, 20, 16, 45);
  CHECK(!w.book().state().positions.count("tam-KKK"));
  std::vector<std::string> st = steps_of(w, "2026-12-09");
  CHECK_EQ(std::count(st.begin(), st.end(), "intraday+"), 25);   // 09:50 to 15:50
  same_after_rebuild(w, AT("2026-12-09", 17, 0));
}

// The pass times, as the old OSA's: TAM 09:50 to 15:50 every 15 minutes, FAM 10:35 to 15:35 every hour and 15:50; an early
// close (12/24, 13:00) ends them at 12:50
TEST(a467_pass_times) {
  auto hm = [](const std::vector<Ts> &v) {
    std::string s;
    for(Ts t : v) s += cal::hhmm(cal::to_et(t).minute) + " ";
    return s;
  };
  CHECK_EQ(hm(hold_pass_times("fam", D("2026-12-09"))), std::string("10:35 11:35 12:35 13:35 14:35 15:35 15:50 "));
  std::vector<Ts> t = hold_pass_times("tam", D("2026-12-09"));
  CHECK_EQ(t.size(), 25u);
  CHECK_EQ(hm({t.front(), t[1], t.back()}), std::string("09:50 10:05 15:50 "));
  CHECK_EQ(hm(hold_pass_times("fam", D("2026-12-24"))), std::string("10:35 11:35 12:35 12:50 "));
}

// A manager started at 11:02. MMM is held from 12/08 (50 @ 50.00, stop 45.00): its stop is a resting order, so the 09:35
// bar (low 44.50, open 46.00) sold it @ 45.00. NNN is a new plan at 30.00: its buy is placed at 11:02, so the 10:00
// bar's low 29.50 is gone by; the 12:00 bar (low 29.80) buys 83 @ 30.00.
TEST(a467_a_late_start_buys_nothing_in_the_past) {
  World w("hold_late", "tam_public");
  w.src.add(plan_json("tam-MMM", "MMM", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("MMM", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("MMM", "2026-12-08", 50.50, 50.60, 49.90, 50.10);
  w.src.bar("NNN", "2026-12-08", 30.20, 30.40, 30.10, 30.20);
  w.day("2026-12-08");
  w.src.add(plan_json("tam-NNN", "NNN", "2026-12-08T20:30:00-05:00", 30.00, 27.00, {{35.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.flat5("MMM", "2026-12-09", 47.00);
  w.src.bar5("MMM", "2026-12-09", 9, 35, 46.00, 46.00, 44.50, 45.50);
  w.src.flat5("NNN", "2026-12-09", 30.20);
  w.src.bar5("NNN", "2026-12-09", 10, 0, 30.00, 30.10, 29.50, 29.90);
  w.src.bar5("NNN", "2026-12-09", 12, 0, 30.10, 30.10, 29.80, 30.00);
  through(w, "2026-12-09", 11, 0, 11, 30);
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@45.0 sl"};
  CHECK(w.fills() == want);
  through(w, "2026-12-09", 11, 35, 16, 45);
  want.push_back("2026-12-09 BUY 83@30.0 e");
  CHECK(w.fills() == want);
}

// The hold AI is asked at the morning step and then at its book's own times (A468); its positions are watched and its orders kept all day
TEST(a468_the_ai_is_called_through_the_day) {
  World w("hold_ai_day", "tam_ai", [](J &j) { j["enabled"] = true; });
  CostStub ai(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("AAA", 50.00, 45.00, {52.00}, J{{"shares", 10}})})}}, 0.25);
  w.mgr->set_ai_model("h", &ai);
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.flat5("AAA", "2026-12-08", 50.20);
  w.src.bar5("AAA", "2026-12-08", 10, 0, 50.20, 50.20, 49.90, 50.10);
  w.src.bar5("AAA", "2026-12-08", 14, 0, 51.00, 52.40, 51.00, 52.20);
  through(w, "2026-12-08", 9, 30, 10, 35);
  CHECK_EQ(ai.calls, 1);
  CHECK_EQ(ai.last_context["calls"].dump(), std::string(R"(["09:40","10:40","11:40","12:40","13:40","14:40","15:40"])"));
  w.restart();   // a restart does not ask again before the next call's time
  w.mgr->set_ai_model("h", &ai);
  through(w, "2026-12-08", 10, 36, 10, 36);
  CHECK_EQ(ai.calls, 1);
  through(w, "2026-12-08", 10, 40, 10, 55);
  CHECK_EQ(ai.calls, 2);
  CHECK(w.book().state().positions.count("ai-2026-12-08-AAA") && w.book().state().positions.count("ai-2026-12-08-AAA-2"));   // the same stock again: a second plan
  through(w, "2026-12-08", 11, 0, 16, 45);
  CHECK_EQ(ai.calls, 7);
  CHECK_EQ(w.book().state().ai_cost, 7 * 0.25);
  std::vector<std::string> f = w.fills();
  CHECK(f.size() >= 2 && f[0] == "2026-12-08 BUY 10@50.0 e" && std::count(f.begin(), f.end(), "2026-12-08 SELL 10@52.0 t1") >= 1);
  same_after_rebuild(w, AT("2026-12-08", 17, 0));
  // FAM: the morning step and 15:35
  World v("hold_ai_fam_day", "fam_ai", [](J &j) { j["enabled"] = true; });
  CostStub two(J{{"schema", "hold_plan/1"}}, 0.0);
  v.mgr->set_ai_model("h", &two);
  through(v, "2026-12-08", 9, 30, 15, 30);
  CHECK_EQ(two.calls, 1);
  through(v, "2026-12-08", 15, 35, 16, 45);
  CHECK_EQ(two.calls, 2);
}

// A486 (12/23 15:40): the manager was down at the 14:40 call and back at 15:40:01: that late call is also the 15:40:20 one.
// Before, tam_ai was asked at 15:40:01 and again at 15:40:32.
TEST(a486_a_late_call_takes_the_place_of_the_next) {
  World w("hold_ai_late_call", "tam_ai", [](J &j) { j["enabled"] = true; });
  CostStub ai(J{{"schema", "hold_plan/1"}, {"plans", J::array()}}, 0.0);
  w.mgr->set_ai_model("h", &ai);
  through(w, "2026-12-08", 9, 30, 9, 45);
  CHECK_EQ(ai.calls, 1);
  w.restart();
  w.mgr->set_ai_model("h", &ai);
  w.mgr->cycle(AT("2026-12-08", 11, 40) + 1);
  CHECK_EQ(ai.calls, 2);
  w.mgr->cycle(AT("2026-12-08", 11, 40) + 32);
  w.mgr->cycle(AT("2026-12-08", 11, 41));
  CHECK_EQ(ai.calls, 2);
  w.mgr->cycle(AT("2026-12-08", 12, 40) + 32);   // the next one is at its own time
  CHECK_EQ(ai.calls, 3);
}

// A487: a core with open_at 09:30 is asked first at the open; the number of calls is the same
TEST(a487_the_ai_cores_start_at_the_open) {
  for(const std::string core : {"tam_ai", "fam_ai"}) {
    World w("hold_ai_at_open_" + core, core, [&](J &j) {
      j["enabled"] = true;
      j["hold"]["open_at"] = "09:30";
    });
    CostStub ai(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("AAA", 51.00, 45.00, {60.00}, J{{"shares", 10}})})}}, 0.0);
    w.mgr->set_ai_model("h", &ai);
    w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
    w.src.flat5("AAA", "2026-12-08", 50.20);
    through(w, "2026-12-08", 9, 30, 9, 41);
    CHECK_EQ(ai.calls, 1);
    CHECK_EQ(ai.last_context["calls"][0].get<std::string>(), std::string("09:30"));
    CHECK_EQ(ai.last_context["calls"].size(), size_t(core == "tam_ai" ? 7 : 2));
    CHECK(w.fills() == std::vector<std::string>{"2026-12-08 BUY 10@50.2 e"});   // the bar of 09:35
  }
}

// A469: the AI reads the whole market and buys a stock the feed does not carry: planned at the table's price, its symbol sent to
// the feed in the same cycle, bought only on a 5-minute bar that began after the order. Its list of stocks is kept.
TEST(a469_the_ai_screens_the_market_itself) {
  World w("hold_ai_screen", "tam_ai", [](J &j) { j["enabled"] = true; });
  w.osa = w.prod_root + "/osa";
  w.restart();
  const std::string snaps = w.osa + "/market/snapshots/sip/";
  fs::create_directories(snaps);
  auto snap = [&](Ts at, double p) {
    std::ofstream(snaps + std::to_string(at) + ".json")
        << J{{"NEW", {{"latestTrade", {{"p", p}, {"t", "2026-12-08T14:39:00Z"}}}, {"dailyBar", {{"o", 9.5}, {"h", 10.2}, {"l", 9.4}, {"c", p}, {"v", 5000}, {"t", "2026-12-08T05:00:00Z"}}},
                      {"prevDailyBar", {{"c", 8.0}, {"v", 900}}}}}}.dump();
  };
  snap(AT("2026-12-08", 9, 39), 10.00);
  snap(AT("2026-12-08", 9, 55), 99.00);   // later than the call: not known yet
  CostStub ai(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("NEW", 10.50, 0, {}, J{{"shares", 10}})})},
                {"screen", J::array({J{{"symbol", "new"}, {"side", "long"}, {"score", 90}}, "BBB", J{{"score", 1}}})}, {"screen_why", "test"},
                {"suggest", J::array({J{{"setting", "plan_dollars"}, {"value", 9}, {"why", "w"}}})}},
              0.0);
  w.mgr->set_ai_model("h", &ai);
  atomic_write(w.prod_root + "/learning/brief.md", "x");   // A472: there are learning tables
  through(w, "2026-12-08", 9, 30, 9, 41);
  CHECK_EQ(ai.calls, 1);
  CHECK_EQ(ai.last_context["learning"].value("folder", ""), w.prod_root + "/learning");
  CHECK_EQ(read_jsonl(w.prod_root + "/cores/h/suggestions.jsonl").at(0).value("setting", ""), std::string("plan_dollars"));
  CHECK_EQ(ai.last_context["market_table"].value("time", ""), std::string("2026-12-08T09:39:00"));
  CHECK_EQ(w.book().mark_of("NEW"), px(10.00));
  J f;
  CHECK(read_json(hold_symbols_path(w.prod_root), f) && f["symbols"] == J::array({"NEW"}));
  CHECK(read_json(w.prod_root + "/screeners/h/screen.json", f));
  CHECK_EQ(f["picks"].dump(), std::string(R"([{"score":90,"side":"long","symbol":"NEW"},{"symbol":"BBB"}])"));
  through(w, "2026-12-08", 9, 42, 9, 59);
  CHECK(w.fills().empty());   // no bar of the feed: no fill, whatever the table says
  w.src.bar5("NEW", "2026-12-08", 9, 35, 9.00, 9.10, 8.90, 9.00);    // the feed's bars of before the order come with it
  w.src.bar5("NEW", "2026-12-08", 10, 0, 10.20, 10.30, 10.10, 10.20);
  through(w, "2026-12-08", 10, 0, 10, 10);
  CHECK(w.fills() == std::vector<std::string>{"2026-12-08 BUY 10@10.2 e"});
}

// A470: the AI sells short. AAA sold at 50.20 (its limit 50.00 or better), half covered at the target 48.00, the stop moved
// to 51.00 and hit there; the money is set aside while it is short and the book is the same after a restart and a rebuild.
TEST(a470_the_ai_sells_short) {
  World w("hold_ai_short", "tam_ai", [](J &j) { j["enabled"] = true; });
  w.mgr->cycle(AT("2026-12-08", 8, 0));   // the core is loaded by the first cycle
  const Money start = w.book().state().cash;
  const J s{{"ticker", "AAA"}, {"side", "short"}, {"sell", 50.00}, {"stop", 55.00}, {"targets", J::array({J{{"price", 48.00}, {"part", 0.5}}})}, {"shares", 100}};
  CostStub ai(J{{"schema", "hold_plan/1"}, {"plans", J::array({s})}}, 0.0);
  w.mgr->set_ai_model("h", &ai);
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.flat5("AAA", "2026-12-08", 50.20);
  w.src.bar5("AAA", "2026-12-08", 10, 0, 49.00, 49.20, 47.90, 48.50);
  through(w, "2026-12-08", 9, 30, 9, 55);
  const std::string id = "ai-2026-12-08-AAA";
  CHECK(w.book().state().positions.count(id) && w.book().state().positions.at(id).is_short());
  CHECK_EQ(w.book().state().cash, start - px(50.20) * 100);
  CHECK_EQ(w.equity(), start);
  through(w, "2026-12-08", 10, 0, 10, 10);   // half at 48.00: + 2.20 x 50; the other half is back at 50.20
  CHECK_EQ(w.book().state().positions.at(id).realized, px(2.20) * 50);
  CHECK_EQ(w.equity(), start + px(2.20) * 50);
  w.restart();
  CostStub move(J{{"schema", "hold_plan/1"}, {"adjust", J::array({J{{"ticker", "AAA"}, {"stop", 49.00}}, J{{"ticker", "AAA"}, {"stop", 51.00}}})}}, 0.0);
  w.mgr->set_ai_model("h", &move);
  w.src.bar5("AAA", "2026-12-08", 11, 30, 50.50, 51.40, 50.40, 51.20);
  through(w, "2026-12-08", 10, 15, 10, 55);
  CHECK_EQ(move.calls, 1);
  CHECK(move.last_context["positions"].size() == 1 && move.last_context["positions"][0].value("side", "") == "short");
  through(w, "2026-12-08", 11, 0, 11, 35);
  CHECK(w.fills() == std::vector<std::string>({"2026-12-08 SHORT 100@50.2 e", "2026-12-08 COVER 50@48.0 t1", "2026-12-08 COVER 50@51.0 sl"}));
  through(w, "2026-12-08", 11, 45, 16, 45);
  CHECK_EQ(w.book().state().cash, start + px(2.20) * 50 - px(0.80) * 50);
  CHECK(w.book().state().positions.empty() && w.book().state().closed.back().is_short);
  CHECK_EQ(w.book().state().closed.back().risk, px(50.20) * 100 / px(50.00) * px(55.00) - px(50.20) * 100);
  bool told = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/h/hold/journal.jsonl")) told = told || (r.value("type", "") == "retire" && r.value("borrow", "") == "borrow not checked, no fee charged");
  CHECK(told);
  same_after_rebuild(w, AT("2026-12-08", 17, 0));
}

// A470: what is owed on a short: the dividend; a reverse split; a price over the stop: no sale; a plan that is no short
TEST(a470_a_short_owes_the_dividend_and_splits) {
  HoldBook book{HoldSettings()};
  const Money start = book.state().cash;
  J e{{"ticker", "AAA"}, {"side", "short"}, {"sell", 10.00}, {"stop", 12.00}, {"shares", 15}};
  HoldPlan p = hold_ai_plans(J{{"plans", J::array({e})}}, D("2026-12-08"), AT("2026-12-08", 9, 40), "tam").at(0);
  HoldPlan back;
  CHECK(parse_hold_plan(hold_plan_json(p), back) && back.is_short && back.stop == px(12.00));
  book.adopt(p, AT("2026-12-08", 9, 40));
  CHECK(book.buy(p.id, "e", 15, px(10.00), AT("2026-12-08", 9, 40)));
  CHECK_EQ(book.on_bar("AAA", Bar{AT("2026-12-08", 9, 40), px(10.00), px(10.00), px(10.00), px(10.00), 100000}).size(), 1u);
  book.mark("AAA", px(10.00));
  CHECK_EQ(book.equity(), start);
  CHECK_EQ(book.apply_dividends({Dividend{"AAA", "2026-12-09", 0.10}}, D("2026-12-09"), AT("2026-12-09", 9, 30)), 1);
  CHECK_EQ(book.equity(), start - px(0.10) * 15);
  Split r;
  r.symbol = "AAA", r.ex_date = "2026-12-10", r.new_rate = 1, r.old_rate = 10;
  CHECK_EQ(book.apply_splits({r}, D("2026-12-10"), AT("2026-12-10", 9, 30)), 1);
  CHECK_EQ(book.state().positions.at(p.id).shares, 1);
  CHECK_EQ(book.equity(), start - px(0.10) * 15);   // the half share is paid at the price it was sold for: nothing gained or lost
  CHECK_EQ(book.state().positions.at(p.id).stop, px(120.00));
  auto err = [&](J x) { return hold_plan_error(x, D("2026-12-08")); };
  CHECK(err(e).empty());
  e["stop"] = 9.00;
  CHECK(!err(e).empty());
  e.erase("stop");
  CHECK(err(e).empty());
  e["side"] = "sideways";
  CHECK(!err(e).empty());
}

// The owner's sale while the market is open goes at the next 5-minute bar, not at the next day's open
TEST(a467_a_manual_sale_is_made_the_same_day) {
  World w("hold_man_day", "tam_public");
  w.src.add(plan_json("tam-PPP", "PPP", ISS, 50.00, 45.00, {{60.00, 1.0}}, "2026-12-11T16:00:00-05:00", FAR));
  w.src.bar("PPP", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  w.src.bar("PPP", "2026-12-08", 50.50, 50.60, 49.90, 50.10);
  w.day("2026-12-08");
  w.src.flat5("PPP", "2026-12-09", 51.00);
  through(w, "2026-12-09", 9, 30, 12, 10);
  fs::create_directories(w.prod_root + "/cores/h/manual/requests");
  const std::string id = "20261209T121300-0001";
  J q{{"schema", "manual_order/1"}, {"id", id}, {"core", "h"}, {"action", "sell"}, {"symbol", "PPP"}, {"created", "2026-12-09T12:13:00"}}, done;
  atomic_write(w.prod_root + "/cores/h/manual/requests/" + id + ".json", q.dump());
  w.mgr->cycle(AT("2026-12-09", 12, 13));
  CHECK(read_json(w.prod_root + "/cores/h/manual/done/" + id + ".json", done));
  CHECK_EQ(done["result"].value("reason", ""), std::string("1 position(s) offered at the market now"));
  through(w, "2026-12-09", 12, 20, 12, 20);   // the 12:15 bar: the first that began after the order
  std::vector<std::string> want = {"2026-12-08 BUY 50@50.0 e", "2026-12-09 SELL 50@51.0 x"};
  CHECK(w.fills() == want);
}

// A bar the feed is still writing is not given to the book: it is read once, when the feed says it is done
TEST(a467_a_forming_bar_waits) {
  std::string osa = osa_test::scratch("hold_forming");
  fs::create_directories(osa + "/market/feed/2026-12-11");
  auto line = [](Ts ts, double l, int f) {
    return "{\"k\": \"m\", \"s\": \"META\", \"ts\": " + std::to_string(ts) + ", \"o\": 10.0, \"h\": 11.0, \"l\": " + J(l).dump() + ", \"c\": 10.5, \"v\": 100.0, \"f\": " +
           std::to_string(f) + "}\n";
  };
  const std::string path = osa + "/market/feed/2026-12-11/bars.jsonl";
  const Ts t = AT("2026-12-11", 9, 30), at = cal::from_et(D("2026-12-11"), 575, 20);
  std::ofstream(path) << line(t, 9.9, 0);
  OsaHoldSource src(osa, "tam", "");
  std::vector<Bar> v;
  CHECK(src.bars5("META", D("2026-12-11"), at, v));
  CHECK(!src.bars5_final("META", D("2026-12-11"), at, v));
  CHECK(src.bars5_final("META", D("2026-12-11"), t + 300 + 600, v));   // never finished: settled after 10 minutes
  std::ofstream(path, std::ios::app) << line(t, 9.2, 1);
  CHECK(src.bars5_final("META", D("2026-12-11"), at, v));
  CHECK(v.size() == 1 && v[0].l == px(9.2));
}

// A488: the AI cores as shipped: a day from 04:00 to 20:00, 7 and 2 calls
J shipped_ai(const std::string &core, J &j) {
  J s;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/cores/" + core + "/core.json", s));
  j["enabled"] = true;
  for(const char *k : {"open_at", "close_delay_min", "extended_hours"}) j["hold"][k] = s["hold"][k];
  j["ai"]["hold_call_times"] = s["ai"]["hold_call_times"];
  return s;
}
void ext_bars(World &w, const char *s, const char *day, double p) {
  for(int m = 240; m < 1200; m += 5) w.src.bar5(s, day, m / 60, m % 60, p, p, p, p);
}

// Bought before the open at 08:05, its target sold after the close; the evening step is at 20:15
TEST(a488_the_ai_cores_trade_outside_the_session) {
  World w("hold_ai_ext", "tam_ai", [](J &j) { shipped_ai("tam_ai", j); });
  CostStub ai(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("AAA", 51.00, 45.00, {60.00}, J{{"shares", 10}})})}}, 0.0);
  w.mgr->set_ai_model("h", &ai);
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  ext_bars(w, "AAA", "2026-12-08", 50.20);
  w.src.bar5("AAA", "2026-12-08", 17, 30, 60.5, 61, 60.4, 60.8);
  through(w, "2026-12-08", 4, 0, 8, 10);
  CHECK_EQ(ai.calls, 1);
  CHECK(ai.last_context["calls"] == (J{"08:00", "09:30", "11:00", "12:30", "14:00", "15:30", "17:00"}));
  CHECK_EQ(ai.last_context.value("calls_left", -1), 6);
  CHECK_EQ(ai.last_context["session"].value("from", ""), std::string("04:00"));
  CHECK_EQ(ai.last_context["session"].value("to", ""), std::string("20:00"));
  CHECK(w.fills() == std::vector<std::string>{"2026-12-08 BUY 10@50.2 e"});
  J none{{"schema", "hold_plan/1"}, {"plans", J::array()}};
  CostStub quiet(none, 0.0);
  w.mgr->set_ai_model("h", &quiet);
  through(w, "2026-12-08", 8, 15, 20, 10);
  CHECK_EQ(quiet.calls, 6);
  CHECK(w.fills() == (std::vector<std::string>{"2026-12-08 BUY 10@50.2 e", "2026-12-08 SELL 10@60.5 t1"}));
  CHECK(w.book().state().last_close.empty());
  w.mgr->cycle(AT("2026-12-08", 20, 16));
  CHECK_EQ(w.book().state().last_close, std::string("2026-12-08"));
  same_after_rebuild(w, AT("2026-12-08", 20, 30));
}

// The rules cores, and an AI core without the setting, keep the regular session on the same feed
TEST(a488_off_means_the_regular_session) {
  World w("hold_ai_no_ext", "tam_ai", [](J &j) { j["enabled"] = true; });
  CostStub ai(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("AAA", 51.00, 45.00, {60.00}, J{{"shares", 10}})})}}, 0.0);
  w.mgr->set_ai_model("h", &ai);
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  ext_bars(w, "AAA", "2026-12-08", 50.20);
  w.src.bar5("AAA", "2026-12-08", 8, 0, 40, 40, 40, 40);
  w.src.bar5("AAA", "2026-12-08", 16, 10, 40, 40, 40, 40);
  through(w, "2026-12-08", 4, 0, 9, 35);
  CHECK_EQ(ai.calls, 0);
  through(w, "2026-12-08", 9, 40, 16, 45);
  CHECK_EQ(ai.last_context["session"].value("from", ""), std::string("09:30"));
  for(const std::string &f : w.fills()) CHECK(f.find("SELL") == std::string::npos);
  CHECK_EQ(w.book().state().last_close, std::string("2026-12-08"));
}

// A stop touched before the open sells at the next bar's open, also when the manager was restarted in between
TEST(a488_a_touched_stop_survives_a_restart) {
  World w("hold_ai_ext_stop", "tam_ai", [](J &j) { shipped_ai("tam_ai", j); });
  CostStub ai(J{{"schema", "hold_plan/1"}, {"plans", J::array({ai_plan("AAA", 51.00, 45.00, {}, J{{"shares", 10}})})}}, 0.0);
  w.mgr->set_ai_model("h", &ai);
  w.src.bar("AAA", "2026-12-07", 50.40, 50.60, 50.10, 50.50);
  ext_bars(w, "AAA", "2026-12-08", 50.20);
  w.src.bar5("AAA", "2026-12-08", 8, 30, 50, 50, 44, 44.5);
  w.src.bar5("AAA", "2026-12-08", 8, 35, 46, 47, 46, 47);
  through(w, "2026-12-08", 4, 0, 8, 35);
  CHECK_EQ(w.fills().size(), size_t(1));
  w.restart();
  CostStub quiet(J{{"schema", "hold_plan/1"}, {"plans", J::array()}}, 0.0);
  w.mgr->set_ai_model("h", &quiet);
  through(w, "2026-12-08", 8, 40, 8, 45);
  CHECK(w.fills() == (std::vector<std::string>{"2026-12-08 BUY 10@50.2 e", "2026-12-08 SELL 10@46.0 sl"}));
}

// The AI moves its calls of today, never adds one; a restart keeps its choice and the count
TEST(a488_the_ai_chooses_its_call_times) {
  World w("hold_ai_next_calls", "tam_ai", [](J &j) { shipped_ai("tam_ai", j); });
  J times = J::array({"07:00", "nonsense", "19:58"});   // gone by, no time, too late to run its full time
  for(int m = 0; m < 12; m++) times.push_back("10:" + std::string(m < 2 ? "0" : "") + std::to_string(m * 5));
  CostStub ai(J{{"schema", "hold_plan/1"}, {"next_calls", times}}, 0.0);
  w.mgr->set_ai_model("h", &ai);
  through(w, "2026-12-08", 7, 50, 8, 5);
  CHECK_EQ(ai.calls, 1);
  std::vector<std::string> want = {"10:00", "10:05", "10:10", "10:15", "10:20", "10:25"}, got;   // six were left
  for(Ts t : w.core().ai_call_times(D("2026-12-08"))) got.push_back(cal::hhmm(cal::to_et(t).minute));
  CHECK(got == want);
  w.restart();
  CostStub quiet(J{{"schema", "hold_plan/1"}, {"plans", J::array()}}, 0.0);
  w.mgr->set_ai_model("h", &quiet);
  through(w, "2026-12-08", 9, 30, 9, 55);
  CHECK_EQ(quiet.calls, 0);
  through(w, "2026-12-08", 10, 0, 19, 0);
  CHECK_EQ(quiet.calls, 6);
  CHECK_EQ(w.core().ai_calls_left(D("2026-12-08")), 0);
  through(w, "2026-12-09", 7, 50, 8, 5);   // the next day has the planned times again
  CHECK_EQ(quiet.calls, 7);
  CHECK_EQ(quiet.last_context.value("calls_left", -1), 6);
}

TEST_MAIN()
