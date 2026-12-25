// SPDX-License-Identifier: GPL-3.0-or-later
// The osa_prod manager on a simulated clock over old_osa-shaped files: it trades each finished minute from the bar
// cache and the core's plan CSV, applies a core.json change on the next cycle, a restart rebuilds the day from
// inputs.jsonl to the same journal, and a full clean session writes the ready marker.
#include <algorithm>
#include <chrono>
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <functional>
#include <map>
#include <set>
#include <tuple>
#include <utime.h>

#include "broker_switches.h"
#include "json_get.h"
#include "market_source.h"
#include "news_store.h"
#include "output_root.h"
#include "scenario.h"
#include "plan_list.h"
#include "sip_manager.h"
#include "trade_memory.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static const char *HDR = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n";

struct World {
  std::string osa, prod_root;
  World(const std::string &n) : osa(osa_test::scratch(n + "_osa")), prod_root(osa_test::scratch(n + "_prod_root")) {
    fs::create_directories(osa + "/cores/x/screeners/sip/reports");
    fs::create_directories(osa + "/var/osa_sip/cache/bars1m/2026-12-11");
    J j;
    read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);
    j["name"] = "a";
    j["osa_core"] = "x";
    fs::create_directories(prod_root + "/cores/a");
    std::ofstream(prod_root + "/cores/a/core.json") << j.dump(2);
    plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\n");
    // AAA: 10.00 from 09:30, up to 11.05 at 10:30, then 10.50; BBB flat 5.00 all day
    J a = J::array(), b = J::array();
    for(int m = 9 * 60 + 30; m < 16 * 60; m++) {
      double p = m < 10 * 60 + 30 ? 10.0 : m == 10 * 60 + 30 ? 11.05 : 10.5;
      Ts t = cal::from_et(scen::day(), m);
      char iso[32];
      time_t tt = t;
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      a.push_back(J{{"t", iso}, {"o", p}, {"h", p}, {"l", p}, {"c", p}, {"v", 100}});
      b.push_back(J{{"t", iso}, {"o", 5.0}, {"h", 5.0}, {"l", 5.0}, {"c", 5.0}, {"v", 100}});
    }
    std::ofstream(osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json") << a.dump();
    std::ofstream(osa + "/var/osa_sip/cache/bars1m/2026-12-11/BBB.json") << b.dump();
  }
  void plan(const std::string &text) { std::ofstream(osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv") << text; }
  ManagerOptions opts() const {
    ManagerOptions o;
    o.prod_data = prod_root;
    o.osa_data = osa;
    o.repo = OSA_BUILD_REPO;
    o.run_jobs = false;
    return o;
  }
  std::string journal() const {
    std::string t;
    read_text(prod_root + "/cores/a/2026-12-11/journal.jsonl", t);
    return t;
  }
};

// cycles every 60 s from `from` to `to` (ET minutes of 12/11); at 10:00 the plan CSV gains BBB
static void run(SipManager &m, World &w, int from, int to) {
  for(int mm = from; mm <= to; mm++) {
    if(mm == 10 * 60) w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n");
    m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
}

// A manual buy of a symbol that is not on the core's list (BBB: the list holds AAA only) was placed but never got
// a bar, since the manager read bars only for the list's and the held symbols, so it never filled. A working order's
// symbol is watched now: the 10:00 buy of 100 BBB at 5.00 fills at the next bar.
TEST(manager_manual_buy_off_the_list_gets_its_bars) {
  World w("mg_manual_off_list");
  SipManager m(w.opts());
  for(int mm = 4 * 60; mm <= 10 * 60 + 10; mm++) {
    if(mm == 10 * 60) {
      J r{{"schema", "manual_order/1"}, {"id", "20261211T095930-ab12"}, {"core", "a"}, {"created", "2026-12-11T09:59:30"},
          {"action", "buy"}, {"symbol", "BBB"}, {"shares", 100}, {"limit", 5.00}, {"stop", 4.80}, {"target", 5.50}, {"note", "test"}};
      atomic_write(w.prod_root + "/cores/a/manual/requests/20261211T095930-ab12.json", r.dump());
    }
    m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
  bool bought = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
    if(r.value("type", "") == "fill" && r.value("symbol", "") == "BBB" && r.value("side", "") == "BUY") bought = true;
  CHECK(bought);
}

// A manual request to a core that is not trading waited unanswered until the core traded again, and was then
// refused as stale. Now it is answered at once, refused with the reason: on a Saturday, and on a disabled core.
TEST(manager_manual_request_answered_when_the_core_is_not_trading) {
  auto ask = [](World &w) {
    J r{{"schema", "manual_order/1"}, {"id", "20261212T100000-ab12"}, {"core", "a"}, {"created", ""},
        {"action", "buy"}, {"symbol", "AAA"}, {"shares", 10}, {"limit", 10.00}, {"stop", 9.50}, {"note", "test"}};
    atomic_write(w.prod_root + "/cores/a/manual/requests/20261212T100000-ab12.json", r.dump());
  };
  auto answer = [](World &w) {
    J done;
    if(!read_json(w.prod_root + "/cores/a/manual/done/20261212T100000-ab12.json", done)) return std::string("(none)");
    return done["result"].value("status", "") + ": " + done["result"].value("reason", "");
  };
  World sat("mg_manual_sat");
  ask(sat);
  {
    SipManager m(sat.opts());
    cal::Date d;
    cal::parse_date("2026-12-12", d);
    m.cycle(cal::from_et(d, 10 * 60) + 30);
  }
  CHECK_EQ(answer(sat), std::string("refused: not trading: today is not a trading day"));
  World off("mg_manual_off");
  J j;
  read_json(off.prod_root + "/cores/a/core.json", j);
  j["enabled"] = false;
  std::ofstream(off.prod_root + "/cores/a/core.json") << j.dump(2);
  ask(off);
  {
    SipManager m(off.opts());
    m.cycle(cal::from_et(scen::day(), 10 * 60) + 30);
  }
  CHECK_EQ(answer(off), std::string("refused: not trading: the core is disabled"));
}

// A277: the big day gain gate had no previous close for the symbols the morning's daily stats did not hold (370 of
// 665 names on 12/21), so it never applied to them. A plan row's symbol missing there now gets its levels from the
// market feed's htf cache (bars before the day only; the file holds the day's own bar too), kept in the minute
// record so a restart gives them at the same minute. AAA closed 4.00 on 12/10: at 10.00 (+150%, at the day's high)
// open_momentum's big_day_gain_pct 100 holds it back. Without the htf file AAA is bought (the gate cannot apply).
TEST(a277_a_symbol_learnt_in_the_day_gets_its_previous_close) {
  auto day = [](const std::string &n, bool htf, bool restart) {
    World w(n);
    if(htf) {
      fs::create_directories(w.osa + "/var/osa_sip/cache/htf/2026-12-11");
      J d = J::array();
      for(const char *t : {"2026-12-09T05:00:00Z", "2026-12-10T05:00:00Z", "2026-12-11T05:00:00Z"})
        d.push_back(J{{"t", t}, {"o", 4.0}, {"h", 4.2}, {"l", 3.9}, {"c", std::string(t).rfind("2026-12-11", 0) == 0 ? 10.0 : 4.0}, {"v", 1000}});
      std::ofstream(w.osa + "/var/osa_sip/cache/htf/2026-12-11/AAA.json") << J{{"daily", d}, {"m60", J::array()}}.dump();
    }
    if(restart) {
      { SipManager m(w.opts()); run(m, w, 4 * 60, 10 * 60 + 15); }
      { SipManager m(w.opts()); run(m, w, 10 * 60 + 16, 12 * 60); }
    } else {
      SipManager m(w.opts());
      run(m, w, 4 * 60, 12 * 60);
    }
    return w;
  };
  auto aaa_bought = [](const World &w) {
    for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
      if(r.value("type", "") == "fill" && r.value("symbol", "") == "AAA" && r.value("side", "") == "BUY") return true;
    return false;
  };
  World with = day("mg_a277a", true, false);
  CHECK(!aaa_bought(with));
  J got;
  for(const J &r : read_jsonl(with.prod_root + "/cores/a/2026-12-11/inputs.jsonl"))
    if(r.value("type", "") == "minute" && r.contains("daily")) got = r["daily"];
  CHECK(got.contains("AAA"));
  CHECK_EQ(got["AAA"].value("prior_close", 0.0), 4.0);   // 12/10's close, never the day's own bar
  CHECK_EQ(got["AAA"].value("atr", 1.0), 0.0);           // 2 bars: the prior levels only
  bool waited = false;
  for(const J &r : read_jsonl(with.prod_root + "/cores/a/2026-12-11/decisions.jsonl"))
    if(r.dump().find("big day gain") != std::string::npos) waited = true;
  CHECK(waited);
  // a restart at 10:15 replays the same levels: the same journal
  World again = day("mg_a277b", true, true);
  CHECK(with.journal() == again.journal());
  World without = day("mg_a277c", false, false);
  CHECK(aaa_bought(without));
}

// H18: the news veto read nothing (the setting loaded and no trading code asked). With news_veto on, AAA's offering
// news an hour before refuses its entry (decision news_veto, the order refused with the reason); every answer is kept
// in inputs.jsonl, so a restart answers the same (the same journal). Off (the default): AAA is bought.
TEST(h18_the_news_veto_refuses_an_entry_with_offering_news) {
  auto day = [](const std::string &n, bool on, bool restart) {
    World w(n);
    if(on) {
      J j;
      read_json(w.prod_root + "/cores/a/core.json", j);
      j["settings"]["news_veto"] = true;
      j["settings"]["news_stale_policy"] = "allow";
      std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
    }
    Ts t = cal::from_et(scen::day(), 9 * 60);
    news::Store store(w.prod_root);
    auto off = news::make_item("wires", "AAA Announces Pricing of Registered Direct Offering", news::When::at(t), {"AAA"}, "u1", "",
                               "PR Newswire", "press_release", nullptr, t);
    CHECK(off.has_value());
    if(off) store.add({*off}, t);
    if(restart) {
      { SipManager m(w.opts()); run(m, w, 4 * 60, 10 * 60 + 15); }
      { SipManager m(w.opts()); run(m, w, 10 * 60 + 16, 12 * 60); }
    } else {
      SipManager m(w.opts());
      run(m, w, 4 * 60, 12 * 60);
    }
    return w;
  };
  auto aaa_bought = [](const World &w) {
    for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
      if(r.value("type", "") == "fill" && r.value("symbol", "") == "AAA" && r.value("side", "") == "BUY") return true;
    return false;
  };
  World on = day("mg_h18a", true, false);
  CHECK(!aaa_bought(on));
  int vetoed = 0, recs = 0;
  for(const J &r : read_jsonl(on.prod_root + "/cores/a/2026-12-11/decisions.jsonl"))
    if(r.value("type", "") == "news_veto" && r.value("filter", "") == "refuse") vetoed++;
  for(const J &r : read_jsonl(on.prod_root + "/cores/a/2026-12-11/inputs.jsonl"))
    if(r.value("type", "") == "news_veto") recs++;
  CHECK(vetoed >= 1);
  CHECK(recs >= 1);
  World again = day("mg_h18b", true, true);
  CHECK(on.journal() == again.journal());
  World off = day("mg_h18c", false, false);
  CHECK(aaa_bought(off));
}

TEST(manager_alerts_the_job_slots_missed_while_it_was_down) {   // A207 (with A204's record)
  World w("mg_missed");
  fs::create_directories(w.prod_root + "/etc");
  fs::create_directories(w.prod_root + "/var");
  std::ofstream(w.prod_root + "/etc/jobs.json")
      << R"({"jobs": [{"name": "tick", "command": ["true"], "days": "daily", "every_min": 1, "from": "09:00", "to": "16:00", "timeout_sec": 60}]})";
  long dayno = cal::days_from_civil(scen::day());
  std::ofstream(w.prod_root + "/var/scheduler_done.json") << J{{"schema", "scheduler_done/1"}, {"jobs", {{"tick", {dayno, 600}}}}}.dump();
  ManagerOptions o = w.opts();
  o.run_jobs = true;
  {
    SipManager m(o);
    m.cycle(cal::from_et(scen::day(), 615) + 5);   // up again at 10:15: 10:01 .. 10:12 passed while it was down
    m.cycle(cal::from_et(scen::day(), 616) + 5);   // the next minute: nothing missed
  }
  int alerts = 0;
  std::string text;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "") == "jobs_missed") {
      alerts++;
      text = r.value("text", "");
    }
  CHECK_EQ(alerts, 1);
  CHECK(text.find("12 job slots") != std::string::npos);
  CHECK(text.find("tick 10:01-10:12 (12)") != std::string::npos);
  J kept;
  CHECK(read_json(w.prod_root + "/var/scheduler_done.json", kept));
  CHECK_EQ(kept["jobs"]["tick"][1].get<int>(), 616);
  // the first start without a record (the install): its "missed" are guesses, logged but not alerted
  World f("mg_missed_first");
  fs::create_directories(f.prod_root + "/etc");
  std::ofstream(f.prod_root + "/etc/jobs.json")
      << R"({"jobs": [{"name": "tick", "command": ["true"], "days": "daily", "every_min": 1, "from": "09:00", "to": "16:00", "timeout_sec": 60}]})";
  ManagerOptions fo = f.opts();
  fo.run_jobs = true;
  {
    SipManager m(fo);
    m.cycle(cal::from_et(scen::day(), 615) + 5);
  }
  int first = 0;
  for(const J &r : read_jsonl(f.prod_root + "/var/alerts.jsonl")) first += r.value("key", "") == "jobs_missed";
  CHECK_EQ(first, 0);
}

TEST(manager_trades_a_live_day) {
  World w("mg_day");
  SipManager m(w.opts());
  run(m, w, 4 * 60, 20 * 60 + 5);
  std::vector<std::string> f = scen::fills(w.prod_root + "/cores/a/2026-12-11");
  // AAA: 500 (risk 250 / 0.50) bought 09:35; half at T1 11.00 on the 10:30 bar; the trail moves the stop to
  // 11.05 - 2 x 0.50 = 10.05; 10:31 trades at 10.50 (over it) ... flattened 15:55 at 10.50
  CHECK(!f.empty() && f[0] == "BUY 500@10.0 b1");
  bool bbb = false;
  for(auto &x : f)
    if(x.find("BUY 1250@5.0") == 0) bbb = true;   // BBB seen at 10:00: 250 / 0.20 = 1250 shares
  CHECK(bbb);
  J s;
  CHECK(read_json(w.prod_root + "/cores/a/2026-12-11/summary.json", s));
  CHECK_EQ(s["round_trips"].get<int>(), 2);
  std::string marker;
  CHECK(read_text(w.prod_root + "/var/ready/full_virtual_session.ok", marker));
  CHECK(marker.rfind("2026-12-11", 0) == 0);
}

TEST(manager_restart_rebuilds_the_same_day) {
  World one("mg_one"), two("mg_two");
  {
    SipManager m(one.opts());
    run(m, one, 4 * 60, 20 * 60 + 5);
  }
  {
    SipManager m(two.opts());
    run(m, two, 4 * 60, 11 * 60);   // the manager stops at 11:00 ...
  }
  {
    SipManager m(two.opts());       // ... and a new one goes on
    run(m, two, 11 * 60 + 1, 20 * 60 + 5);
  }
  CHECK(!one.journal().empty());
  CHECK(one.journal() == two.journal());
}

// A198 (ocacore_sim findings 1, 2): a plan row is traded from the minute in which it was first seen, never earlier.
// The manager trades a minute lag_sec after it ends (75 s here); BBB enters the plan file at the 10:00:30 cycle, when
// minutes up to 09:58 are due. Before, the file was read as each minute was traded, so BBB went to minute 09:58, about
// two minutes before it existed. Now it waits for the 10:00 minute (it ends 10:01:00, after 10:00:30).
static int first_minute_with(const std::string &inputs, const std::string &sym) {
  std::ifstream in(inputs);
  std::string line;
  while(std::getline(in, line)) {
    J r = J::parse(line, nullptr, false);
    if(r.is_discarded() || r.value("type", "") != "minute") continue;
    for(const J &x : r["rows"])
      if(x.value("ticker", "") == sym) return r["m"].get<int>();
  }
  return -1;
}

TEST(manager_plan_row_waits_for_the_minute_it_was_seen) {
  World w("mg_rowtime");
  SipManager m(w.opts());
  run(m, w, 4 * 60, 11 * 60);
  std::string in = w.prod_root + "/cores/a/2026-12-11/inputs.jsonl";
  CHECK_EQ(first_minute_with(in, "BBB"), 10 * 60);
  int aaa = first_minute_with(in, "AAA");   // in the file from the start: the first cycle (04:00:30) saw it
  CHECK(aaa >= 4 * 60 && aaa < 4 * 60 + 5);
  std::string text;
  CHECK(read_text(in, text));
  CHECK(text.find("\"type\":\"rows_seen\"") != std::string::npos);
}

// A198: a late start (the manager first runs at 09:20) does not hand the file's rows to 04:00: they wait for the
// minute in which the manager first read them
TEST(manager_late_start_does_not_use_the_plan_early) {
  World w("mg_late");
  SipManager m(w.opts());
  run(m, w, 9 * 60 + 20, 11 * 60);
  int aaa = first_minute_with(w.prod_root + "/cores/a/2026-12-11/inputs.jsonl", "AAA");
  CHECK_EQ(aaa, 9 * 60 + 20);
}

// A198 (finding 4): a restart right after a plan row came in, before its minute was traded, keeps the row. Before,
// the restart marked every row of the file as seen, so a row that came in the last lag_sec before a stop (or while
// the manager was down) was never traded.
TEST(manager_restart_keeps_a_row_not_yet_traded) {
  World one("mg_keep_one"), two("mg_keep_two");
  {
    SipManager m(one.opts());
    run(m, one, 4 * 60, 20 * 60 + 5);
  }
  {
    SipManager m(two.opts());
    run(m, two, 4 * 60, 10 * 60);   // stops at the 10:00:30 cycle: BBB read, its minute not traded yet
  }
  {
    SipManager m(two.opts());
    run(m, two, 10 * 60 + 1, 20 * 60 + 5);
  }
  CHECK(one.journal().find("BBB") != std::string::npos);
  CHECK(one.journal() == two.journal());
}

// A198: a row that came while the manager was down is traded from the restart on
TEST(manager_restart_trades_a_row_that_came_while_down) {
  World w("mg_down");
  {
    SipManager m(w.opts());
    run(m, w, 4 * 60, 9 * 60 + 58);   // BBB not in the file yet
  }
  w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n");
  {
    SipManager m(w.opts());
    for(int mm = 10 * 60 + 5; mm <= 20 * 60 + 5; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
  CHECK(w.journal().find("BBB") != std::string::npos);
}

// A198: the simulator's live_equals_replay check (and its crash day) on the recorded 12/11 day of the PROD core (public): the manager's
// live path (the plan CSV rewritten when each row was first seen, its mtime that time; production timing: 360 s lag,
// a cycle every 15 s) trades exactly the fills of the same manager handed the rows at their recorded times. Before
// A198 the live path handed each row to minutes up to the lag before it existed (ocacore_sim: 17 or 18 fills against
// 14, a different day each run).
TEST(manager_live_path_equals_the_recorded_day) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A199 (ocacore_sim finding 6): AAA's feed stops after 10:59 and comes back at 11:25 with the missing minutes; the
// 11:05 bar traded under the trailing stop (10.05). The held symbol with no bars is alerted (held_no_bars), the bars
// that came late are counted (late_bars in the summary, alerted from 5) and the stop fills on its late bar at the stop
// (10.05), not on a later bar; a restart rebuilds the same day from inputs.jsonl.
static void aaa_bars(World &w, int upto, bool dip) {
  J a = J::array();
  for(int m = 9 * 60 + 30; m < 16 * 60 && m <= upto; m++) {
    double p = m < 10 * 60 + 30 ? 10.0 : m == 10 * 60 + 30 ? 11.05 : 10.5;
    double lo = dip && m == 11 * 60 + 5 ? 9.90 : p;
    Ts t = cal::from_et(scen::day(), m);
    char iso[32];
    time_t tt = t;
    strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
    a.push_back(J{{"t", iso}, {"o", p}, {"h", p}, {"l", lo}, {"c", p}, {"v", 100}});
  }
  std::string f = w.osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json";
  std::ofstream(f) << a.dump();
  // a new mtime for each rewrite (the file is reread when it changes)
  static time_t bump = 1000000000;
  struct utimbuf u{bump, bump};
  bump += 10;
  ::utime(f.c_str(), &u);
}

TEST(manager_late_bars_exit_count_and_alert) {
  World one("mg_late_one"), two("mg_late_two");
  auto day = [](World &w, int from, int to) {
    SipManager m(w.opts());
    for(int mm = from; mm <= to; mm++) {
      if(mm == 4 * 60) aaa_bars(w, 10 * 60 + 59, true);
      if(mm == 11 * 60 + 25) aaa_bars(w, 16 * 60, true);
      if(mm == 10 * 60) w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n");
      m.cycle(cal::from_et(scen::day(), mm) + 30);
    }
  };
  day(one, 4 * 60, 20 * 60 + 5);
  std::vector<std::string> f = scen::fills(one.prod_root + "/cores/a/2026-12-11");
  bool stop_at_trail = false;
  for(auto &x : f)
    if(x.find("SELL 250@10.05") == 0) stop_at_trail = true;
  CHECK(stop_at_trail);
  J s;
  CHECK(read_json(one.prod_root + "/cores/a/2026-12-11/summary.json", s));
  CHECK(s["late_bars"].get<int>() >= 20);
  int late = 0, gap = 0;
  for(const J &r : read_jsonl(one.prod_root + "/var/alerts.jsonl")) {
    if(r.value("key", "") == "late_bars:a:2026-12-11") late++;
    if(r.value("key", "") == "held_no_bars:a:2026-12-11:AAA") gap++;
  }
  CHECK_EQ(late, 1);
  CHECK(gap >= 1);
  std::string journal = one.journal();
  CHECK(journal.find("A199") != std::string::npos);   // the fill's why names the late bar
  // the same day with a restart at 11:40
  day(two, 4 * 60, 11 * 60 + 40);
  day(two, 11 * 60 + 41, 20 * 60 + 5);
  CHECK(one.journal() == two.journal());
}

// 12/24 (late_bars on public_hv, first OPEN 06:56; the AI Trader, first FOFO 11:46): a stock that left the list and rejoins
// it is reread with the feed's refill of its day. The minutes refilled from before it left are no late bars (nothing
// followed it in between); a gap the refill fills for a stock followed minute by minute still is (A199)
TEST(late_bars_only_for_stocks_followed_minute_by_minute) {
  std::string osa = osa_test::scratch("late_rejoin");
  cal::Date day = scen::day();
  std::string dir = osa + "/var/osa_sip/cache/bars1m/" + cal::iso(day);
  std::filesystem::create_directories(dir);
  static time_t bump = 1100000000;
  auto write = [&](const std::string &sym, const std::vector<int> &minutes) {
    J a = J::array();
    for(int m : minutes) {
      time_t tt = cal::from_et(day, m);
      char iso[32];
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      a.push_back(J{{"t", iso}, {"o", 5.0}, {"h", 5.0}, {"l", 5.0}, {"c", 5.0}, {"v", 100}});
    }
    std::string f = dir + "/" + sym + ".json";
    std::ofstream(f) << a.dump();
    struct utimbuf u{bump, bump};
    bump += 10;
    ::utime(f.c_str(), &u);
  };
  LiveSource src(osa, osa + "/plan.csv");
  auto at = [&](int m) { return cal::from_et(day, m); };
  const int t0 = 10 * 60;
  write("FOL", {t0, t0 + 1, t0 + 3});       // followed every minute; 10:02 missing
  write("REJ", {t0});                       // followed 10:00-10:02, then off the list, back at 10:10
  for(int m = t0; m <= t0 + 2; m++) src.bars_at(day, at(m), {"FOL", "REJ"});
  src.bars_at(day, at(t0 + 3), {"FOL"});
  write("FOL", {t0, t0 + 1, t0 + 2, t0 + 3, t0 + 4});   // the refill brings 10:02
  std::vector<int> all;
  for(int m = t0; m <= t0 + 10; m++) all.push_back(m);
  write("REJ", all);                                     // REJ's refill: 10:00 .. 10:10
  for(int m = t0 + 4; m <= t0 + 9; m++) src.bars_at(day, at(m), {"FOL"});
  std::vector<std::pair<std::string, Bar>> late = src.take_late();
  CHECK_EQ(late.size(), static_cast<size_t>(1));
  if(!late.empty()) CHECK(late[0].first == "FOL" && late[0].second.t == at(t0 + 2));
  src.bars_at(day, at(t0 + 10), {"FOL", "REJ"});   // REJ rejoins: its 10:01 and 10:02 were missing while followed
  CHECK(src.take_late().empty());
}

// A200 (ocacore_sim finding 5): OOA rewrites AAA's activity file every few seconds (epoch = the write time) with a
// bearish lean, and the core filters entries on the lean. The manager trades a minute 75 s after it ends: before
// A200 the file it read then was "from the future" for the minute, the lean was absent and AAA was bought; now the
// cycle's readings answer the minute from its past, and the entry is refused on the bearish lean.
TEST(manager_options_lean_is_present_on_the_live_path) {
  World w("mg_lean");
  std::string ooa = osa_test::scratch("mg_lean_ooa");
  std::string dir = ooa + "/feed/options/activity/2026-12-11";
  fs::create_directories(dir);
  J j;
  read_json(w.prod_root + "/cores/a/core.json", j);
  j["settings"]["options_lean_filter"] = true;
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
  ManagerOptions o = w.opts();
  o.ooa_data = ooa;
  SipManager m(o);
  time_t bump = 1000000000;
  for(int mm = 4 * 60; mm <= 11 * 60; mm++) {
    for(int sec : {0, 20, 40}) {   // the 20 s cycles, OOA's write 5 s before each
      Ts t = cal::from_et(scen::day(), mm) + sec;
      J a{{"schema", "ooa_options_activity/1"}, {"ticker", "AAA"}, {"epoch", t - 5}, {"near_call_volume", 100},
          {"near_put_volume", 3000}, {"call_volume", 400}, {"put_volume", 5000},
          {"flags", J::array({"heavy_put_volume", "put_buying_at_ask"})}};
      std::ofstream(dir + "/AAA.json") << a.dump();
      struct utimbuf u{bump, bump};
      bump += 10;
      ::utime((dir + "/AAA.json").c_str(), &u);
      m.cycle(t);
    }
  }
  std::vector<std::string> f = scen::fills(w.prod_root + "/cores/a/2026-12-11");
  for(auto &x : f) CHECK(x.find("BUY 500@10.0") != 0);   // AAA not bought
  std::string in;
  CHECK(read_text(w.prod_root + "/cores/a/2026-12-11/inputs.jsonl", in));
  CHECK(in.find("\"lean\":\"bearish\"") != std::string::npos);
  CHECK(in.find("from the future") == std::string::npos);
}

// A201 (owner 12/21, ocacore_sim note 7): AAA's last bar on 12/11 is 15:54, so the 15:55 flatten finds no bar. The
// rules core in virtual keeps the 250 shares (held_at_day_end, carry_out), books no sale at 20:00, and sells them at
// the open of AAA's first bar on 12/14 (10.20): the P&L has only real prices. Before, "SELL 250@10.5 session_end"
// was booked at 20:00 with no bar.
TEST(manager_day_end_without_a_bar_holds_and_sells_next_session) {
  World w("mg_held");
  aaa_bars(w, 15 * 60 + 54, false);
  {
    fs::create_directories(w.osa + "/var/osa_sip/cache/bars1m/2026-12-14");
    cal::Date d2{2026, 12, 14};
    J a = J::array();
    for(int m = 4 * 60; m < 16 * 60; m++) {
      Ts t = cal::from_et(d2, m);
      char iso[32];
      time_t tt = t;
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      a.push_back(J{{"t", iso}, {"o", 10.2}, {"h", 10.2}, {"l", 10.2}, {"c", 10.2}, {"v", 100}});
    }
    std::ofstream(w.osa + "/var/osa_sip/cache/bars1m/2026-12-14/AAA.json") << a.dump();
  }
  SipManager m(w.opts());
  for(int mm = 4 * 60; mm <= 20 * 60 + 5; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  std::vector<std::string> f1 = scen::fills(w.prod_root + "/cores/a/2026-12-11");
  for(auto &x : f1) CHECK(x.find("session_end") == std::string::npos);
  int held = 0;
  J out;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl")) {
    if(r.value("type", "") == "held_at_day_end" && r.value("symbol", "") == "AAA") held++;
    if(r.value("type", "") == "carry_out") out = r;
  }
  CHECK_EQ(held, 1);
  CHECK_EQ(out.value("qty", 0), 250);
  CHECK(out["plan"].value("exit", "") == "next_bar");
  w.plan(HDR);   // no rows on 12/14
  cal::Date d2{2026, 12, 14};
  for(int mm = 4 * 60; mm <= 6 * 60; mm++) m.cycle(cal::from_et(d2, mm) + 30);
  std::vector<std::string> f2 = scen::fills(w.prod_root + "/cores/a/2026-12-14");
  CHECK(f2.size() == 1 && f2[0].find("SELL 250@10.2 carried") == 0);
}

// An AI core gets its own memory folder ($OSA_PROD_DATA/cores/<core>/memory) and one daily review record at review_at
// (here skipped: the stub backend has no review, and never calls an AI); a restart does not review twice
TEST(manager_gives_an_ai_core_its_memory) {
  World w("mg_ai");
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", j);
  j["name"] = "b";
  j["osa_core"] = "x";
  j["ai"]["backend"] = "stub";
  fs::create_directories(w.prod_root + "/cores/b");
  std::ofstream(w.prod_root + "/cores/b/core.json") << j.dump(2);
  {
    SipManager m(w.opts());
    run(m, w, 4 * 60, 17 * 60);
  }
  {
    SipManager m(w.opts());
    run(m, w, 17 * 60 + 1, 20 * 60 + 5);
  }
  CHECK(fs::is_directory(w.prod_root + "/cores/b/memory"));
  CHECK(!fs::exists(w.prod_root + "/cores/a/memory"));   // a rules core has none
  std::vector<J> r = read_jsonl(w.prod_root + "/cores/b/memory/reviews.jsonl");
  CHECK_EQ(r.size(), size_t(1));
  CHECK(!r.empty() && r[0]["day"] == "2026-12-11" && r[0]["result"] == "skipped");
}

// D47: an AI core in virtual holds overnight. Day 1 (Fri 12/11): the AI's plan at 04:01 (recorded in inputs.jsonl,
// as a restart replays it) buys 100 AAA at 10.00 (stop 9.00, target 12.00); neither is reached (AAA 10.00 - 11.05),
// so at 20:00 it is not sold: carry_out, cash 25,000 - 1,000 = 24,000, no round trip. Day 2 (Mon 12/14): carried
// in at 04:00 with its stop and target placed again; AAA opens the 10:00 bar at 12.10, over the target: the target
// sell limit fills at that open, 100 @ 12.10, one round trip of 100 x (12.10 - 10.00) = +210.00 in day 2's realized. A restart at 11:00 on day 2 rebuilds the same
// journal (the carry_in record in inputs.jsonl comes first).
namespace {
struct AiCarry {
  World w;
  explicit AiCarry(const std::string &n) : w(n) {
    fs::remove_all(w.prod_root + "/cores/a");
    J j;
    read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", j);
    j["name"] = "b";
    j["osa_core"] = "x";
    j["ai"]["backend"] = "stub";
    j["ai"]["memory"] = false;
    fs::create_directories(w.prod_root + "/cores/b/2026-12-11");
    std::ofstream(w.prod_root + "/cores/b/core.json") << j.dump(2);
    J plan{{"schema", "trade_plan/1"},
           {"day", "2026-12-11"},
           {"entries", J::array({J{{"ticker", "AAA"}, {"buy", 10.00}, {"stop", 9.00}, {"target", 12.00}, {"shares", 100}}})}};
    append_jsonl(w.prod_root + "/cores/b/2026-12-11/inputs.jsonl",
                 J{{"type", "ai"}, {"t", cal::from_et(scen::day(), 241)}, {"ok", true}, {"fresh", true}, {"decision", plan}, {"cost_usd", 0.0}, {"error", ""}});
    // day 2's bars: AAA 10.50 from 09:30, 12.10 at 10:00, then 11.50
    cal::Date d2{2026, 12, 14};
    fs::create_directories(w.osa + "/var/osa_sip/cache/bars1m/2026-12-14");
    J a = J::array();
    for(int m = 9 * 60 + 30; m < 16 * 60; m++) {
      double p = m < 10 * 60 ? 10.5 : m == 10 * 60 ? 12.1 : 11.5;
      time_t tt = cal::from_et(d2, m);
      char iso[32];
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      a.push_back(J{{"t", iso}, {"o", p}, {"h", p}, {"l", p}, {"c", p}, {"v", 100}});
    }
    std::ofstream(w.osa + "/var/osa_sip/cache/bars1m/2026-12-14/AAA.json") << a.dump();
  }
  void run(SipManager &m, const cal::Date &d, int from, int to) {
    for(int mm = from; mm <= to; mm++) m.cycle(cal::from_et(d, mm) + 30);
  }
  std::string journal(const char *day) const {
    std::string t;
    read_text(w.prod_root + "/cores/b/" + day + "/journal.jsonl", t);
    return t;
  }
};
}  // namespace

// A250b: strong news decides at once. An AI core deciding every 60 minutes: a strong item on the news bus at 10:05
// gives a decision in the next minute (decisions: "woken"; the minute record keeps the wake, so a restart decides at
// the same minute), at most every ai.wake_gap_min; a weak item, or none, does not.
TEST(a250b_strong_news_wakes_an_ai_core) {
  auto day = [](const std::string &n, const char *rating, bool restart) {
    AiCarry w(n);
    J j;
    read_json(w.w.prod_root + "/cores/b/core.json", j);
    j["ai"]["every_min"] = 60;
    j["ai"]["every_min_ext"] = 60;
    std::ofstream(w.w.prod_root + "/cores/b/core.json") << j.dump(2);
    cal::Date d{2026, 12, 11};
    std::string bus = staging_output_root(w.w.prod_root) + "/news/bus/events.jsonl";
    fs::create_directories(fs::path(bus).parent_path());
    std::ofstream(bus) << "";
    {
      SipManager m(w.w.opts());
      w.run(m, d, 4 * 60, 10 * 60 + 5);
      if(rating)
        append_jsonl(bus, J{{"id", "n1"}, {"time", "x"}, {"ts", static_cast<double>(cal::from_et(d, 10 * 60 + 5) + 40)},
                            {"kind", "news"}, {"symbols", J::array({"ACME"})}, {"rating", rating}, {"title", "ACME news"},
                            {"source", "[\"finviz\"]"}});
      if(restart) {
        w.run(m, d, 10 * 60 + 6, 10 * 60 + 20);
      } else {
        w.run(m, d, 10 * 60 + 6, 11 * 60);
      }
    }
    if(restart) {
      SipManager m(w.w.opts());
      w.run(m, d, 10 * 60 + 21, 11 * 60);
    }
    int woken = 0;
    for(const J &r : read_jsonl(w.w.prod_root + "/cores/b/2026-12-11/decisions.jsonl"))
      if(r.value("result", "") == "woken") woken++;
    int wakes = 0;
    for(const J &r : read_jsonl(w.w.prod_root + "/cores/b/2026-12-11/inputs.jsonl"))
      if(r.value("type", "") == "minute" && r.contains("wake")) wakes++;
    return std::make_tuple(woken, wakes, w.journal("2026-12-11"));
  };
  auto strong = day("mg_a250b_s", "up_lot", false);
  CHECK_EQ(std::get<0>(strong), 1);
  CHECK_EQ(std::get<1>(strong), 1);
  auto again = day("mg_a250b_r", "up_lot", true);
  CHECK_EQ(std::get<0>(again), 1);
  CHECK(std::get<2>(again) == std::get<2>(strong));
  auto weak = day("mg_a250b_w", "up_little", false);
  CHECK_EQ(std::get<0>(weak), 0);
  CHECK_EQ(std::get<1>(weak), 0);
  auto none = day("mg_a250b_n", nullptr, false);
  CHECK_EQ(std::get<0>(none), 0);
}

TEST(manager_ai_virtual_holds_overnight) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  AiCarry one("mg_carry1"), two("mg_carry2");
  {
    SipManager m(one.w.opts());
    one.run(m, d1, 4 * 60, 20 * 60 + 5);
    one.run(m, d2, 4 * 60, 20 * 60 + 5);
  }
  // day 1: bought, not sold at the day's end
  std::vector<std::string> f1 = scen::fills(one.w.prod_root + "/cores/b/2026-12-11");
  CHECK(f1.size() == 1 && f1[0].find("BUY 100@10.0") == 0);
  J snap, out;
  for(const J &r : read_jsonl(one.w.prod_root + "/cores/b/2026-12-11/journal.jsonl")) {
    if(r.value("type", "") == "snapshot") snap = r;
    if(r.value("type", "") == "carry_out") out = r;
  }
  CHECK_EQ(snap.value("cash", Money(0)), px(24000.0));
  CHECK_EQ(snap.value("realized", Money(1)), Money(0));
  CHECK_EQ(out.value("qty", 0), 100);
  CHECK_EQ(out.value("cost", Money(0)), px(1000.0));
  CHECK_EQ(out["plan"].value("stop", Px(0)), px(9.0));
  CHECK_EQ(out["plan"].value("t1", Px(0)), px(12.0));
  J s1;
  CHECK(read_json(one.w.prod_root + "/cores/b/2026-12-11/summary.json", s1));
  CHECK_EQ(s1["round_trips"].get<int>(), 0);
  CHECK(s1["carried"].size() == 1 && s1["carried"][0]["symbol"] == "AAA" && s1["carried"][0]["qty"] == 100);
  // day 2: carried in, its target sells it; the round trip is whole
  J in;
  for(const J &r : read_jsonl(one.w.prod_root + "/cores/b/2026-12-14/journal.jsonl"))
    if(r.value("type", "") == "carry_in") in = r;
  CHECK_EQ(in.value("from_day", ""), std::string("2026-12-11"));
  CHECK_EQ(in.value("qty", 0), 100);
  std::vector<std::string> f2 = scen::fills(one.w.prod_root + "/cores/b/2026-12-14");
  CHECK(f2.size() == 1 && f2[0].find("SELL 100@12.1 t1") == 0);
  J s2;
  CHECK(read_json(one.w.prod_root + "/cores/b/2026-12-14/summary.json", s2));
  CHECK_EQ(s2["round_trips"].get<int>(), 1);
  CHECK_EQ(s2["realized"].get<double>(), 210.0);
  CHECK(!s2.contains("carried"));
  for(const J &r : read_jsonl(one.w.prod_root + "/var/alerts.jsonl"))   // A222: an AI core's D47 overnight hold is its plan, not alerted
    CHECK(r.value("key", "").rfind("carried", 0) != 0);
  // the same two days with a restart at 11:00 on day 2: the same journals
  {
    SipManager m(two.w.opts());
    two.run(m, d1, 4 * 60, 20 * 60 + 5);
    two.run(m, d2, 4 * 60, 11 * 60);
  }
  {
    SipManager m(two.w.opts());
    two.run(m, d2, 11 * 60 + 1, 20 * 60 + 5);
  }
  CHECK(!one.journal("2026-12-14").empty());
  CHECK(one.journal("2026-12-11") == two.journal("2026-12-11"));
  CHECK(one.journal("2026-12-14") == two.journal("2026-12-14"));
  // the session's own recovery (a restart in the same day) applies the carry_in too
  CoreConfig cfg;
  std::vector<std::string> errs;
  CHECK(load_core_file(one.w.prod_root + "/cores/b/core.json", cfg, errs));
  Session rs(cfg, one.w.prod_root + "/cores/b/2026-12-14", d2);
  CHECK(rs.recover());
  CHECK_EQ(rs.day_state().cash, px(25210.0));   // 25,000 - 1,000 carried in + 1,210 sold
  CHECK_EQ(rs.day_state().realized, px(210.0));
  CHECK(rs.day_state().closed.size() == 1 && rs.day_state().closed[0].pnl == px(210.0));
}

// 12/24: manager restarts after a day's end. Before, each restart after 20:00 replayed the day, pinned the journal it
// replaced (A283) and wrote the day end again: a second carry_out and snapshot per restart, and the next day carried
// in every copy (100 AAA became 400 after 3 restarts). Now the day end is written once (the session recovers its
// snapshot) and carried_out() takes the first day end's records only: day 2 carries in the one 100 AAA, and its
// journal is the one of the run that never restarted.
TEST(restarts_after_the_close_carry_the_positions_once) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  AiCarry one("mg_carry_rs1"), two("mg_carry_rs2");
  {
    SipManager m(one.w.opts());
    one.run(m, d1, 4 * 60, 20 * 60 + 5);
    one.run(m, d2, 4 * 60, 20 * 60 + 5);
  }
  {
    SipManager m(two.w.opts());
    two.run(m, d1, 4 * 60, 20 * 60 + 5);
  }
  for(int k = 0; k < 3; k++) {   // three restarts after the close, each a few cycles
    SipManager m(two.w.opts());
    two.run(m, d1, 20 * 60 + 6 + 3 * k, 20 * 60 + 8 + 3 * k);
  }
  int outs = 0, snaps = 0;
  for(const J &r : read_jsonl(two.w.prod_root + "/cores/b/2026-12-11/journal.jsonl")) {
    outs += r.value("type", "") == "carry_out";
    snaps += r.value("type", "") == "snapshot";
  }
  CHECK_EQ(outs, 1);
  CHECK_EQ(snaps, 1);
  std::vector<Carry> co = carried_out(two.w.prod_root + "/cores/b/2026-12-11");
  CHECK(co.size() == 1 && co[0].symbol == "AAA" && co[0].qty == 100 && co[0].cost == px(1000.0));
  J s1;
  CHECK(read_json(two.w.prod_root + "/cores/b/2026-12-11/summary.json", s1));
  CHECK(s1["carried"].size() == 1 && s1["carried"][0]["qty"] == 100);
  {
    SipManager m(two.w.opts());
    two.run(m, d2, 4 * 60, 20 * 60 + 5);
  }
  int ins = 0;
  Qty in_qty = 0;
  for(const J &r : read_jsonl(two.w.prod_root + "/cores/b/2026-12-14/journal.jsonl"))
    if(r.value("type", "") == "carry_in") {
      ins++;
      in_qty += r.value("qty", Qty(0));
    }
  CHECK_EQ(ins, 1);
  CHECK_EQ(in_qty, Qty(100));
  CHECK(!one.journal("2026-12-14").empty());
  CHECK(one.journal("2026-12-14") == two.journal("2026-12-14"));
  J s2;
  CHECK(read_json(two.w.prod_root + "/cores/b/2026-12-14/summary.json", s2));
  CHECK_EQ(s2["realized"].get<double>(), 210.0);
}

// a journal written before the fix (each restart after the close added a day end): only the first day end's carry_out
// records count, for every symbol
TEST(carried_out_reads_the_first_day_end_only) {
  World w("mg_carry_rs3");
  std::string f = w.prod_root + "/cores/z/2026-12-11";
  fs::create_directories(f);
  J a{{"type", "carry_out"}, {"symbol", "AAA"}, {"qty", 100}, {"cost", px(1000.0)}}, b{{"type", "carry_out"}, {"symbol", "BBB"}, {"qty", 50}, {"cost", px(500.0)}};
  J snap{{"type", "snapshot"}};
  for(int k = 0; k < 3; k++) {
    append_jsonl(f + "/journal.jsonl", a);
    append_jsonl(f + "/journal.jsonl", b);
    append_jsonl(f + "/journal.jsonl", snap);
  }
  std::vector<Carry> co = carried_out(f);
  CHECK_EQ(co.size(), size_t(2));
  Qty total = 0;
  for(const Carry &c : co) total += c.qty;
  CHECK_EQ(total, Qty(150));
  fs::remove(f + "/journal.jsonl");   // a day that did not finish (no snapshot) carries nothing
  append_jsonl(f + "/journal.jsonl", a);
  CHECK(carried_out(f).empty());
}

// A267: the D47 two days with the core disabled after day 1: the positions it carried in are still managed (its
// target sells AAA at 12.10, as when enabled), and no new entry is taken. Before, a disabled core started no day, so
// the carried AAA had no stop, no target and no sale. A disabled core that carried nothing still starts no day.
TEST(a267_a_disabled_core_still_manages_what_it_carried_in) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14}, d3{2026, 12, 15};
  AiCarry one("mg_a267");
  SipManager m(one.w.opts());
  one.run(m, d1, 4 * 60, 20 * 60 + 5);
  J j;
  CHECK(read_json(one.w.prod_root + "/cores/b/core.json", j));
  j["enabled"] = false;
  std::ofstream(one.w.prod_root + "/cores/b/core.json") << j.dump(2);
  one.run(m, d2, 4 * 60, 20 * 60 + 5);
  J in;
  for(const J &r : read_jsonl(one.w.prod_root + "/cores/b/2026-12-14/journal.jsonl"))
    if(r.value("type", "") == "carry_in") in = r;
  CHECK_EQ(in.value("qty", 0), 100);
  std::vector<std::string> f2 = scen::fills(one.w.prod_root + "/cores/b/2026-12-14");
  CHECK(f2.size() == 1 && f2[0].find("SELL 100@12.1 t1") == 0);
  J s2;
  CHECK(read_json(one.w.prod_root + "/cores/b/2026-12-14/summary.json", s2));
  CHECK_EQ(s2["round_trips"].get<int>(), 1);
  one.run(m, d3, 4 * 60, 5 * 60);   // nothing carried out of day 2: no day 3
  CHECK(!fs::exists(one.w.prod_root + "/cores/b/2026-12-15"));
}

// F11: a manager started late in the day replays the day from 04:00, but the AI is not asked about minutes that
// were already past (more than lag_sec + 600 s before the cycle's clock): an answer about a past minute is no trade
// plan and costs money. Those minutes are recorded as "not asked"; the minutes the manager reaches in time are asked.
TEST(manager_does_not_send_past_minutes_to_the_ai) {
  World w("mg_ai_past");
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", j);
  j["name"] = "b";
  j["osa_core"] = "x";
  j["ai"]["backend"] = "stub";
  fs::create_directories(w.prod_root + "/cores/b");
  std::ofstream(w.prod_root + "/cores/b/core.json") << j.dump(2);
  ManagerOptions o = w.opts();
  Ts first = cal::from_et(scen::day(), 14 * 60) + 30;   // the manager's first cycle: 14:00:30
  {
    SipManager m(o);
    run(m, w, 14 * 60, 15 * 60);
  }
  int past = 0, asked = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/b/2026-12-11/inputs.jsonl")) {
    if(r.value("type", "") != "ai") continue;
    Ts t = r["t"].get<Ts>();
    bool not_asked = r.value("error", "").rfind("not asked", 0) == 0;
    bool was_past = first - t > o.lag_sec + 600;
    if(not_asked != was_past) std::cout << "ai record at " << cal::et_iso(t) << ": " << r.dump() << "\n";
    CHECK_EQ(not_asked, was_past);
    if(not_asked) past++;
    else asked++;
  }
  CHECK(past > 10);    // 04:00 to about 13:48, every 7 / 20 minutes
  CHECK(asked > 3);    // the minutes from about 13:49 on
}

TEST(manager_applies_a_config_change_next_cycle) {
  World w("mg_cfg");
  SipManager m(w.opts());
  run(m, w, 4 * 60, 9 * 60 + 50);
  J j;
  read_json(w.prod_root + "/cores/a/core.json", j);
  j["settings"]["max_risk_per_trade"] = 100;   // BBB at 10:00: 100 / 0.20 = 500 shares
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
  run(m, w, 9 * 60 + 51, 20 * 60 + 5);
  std::vector<std::string> f = scen::fills(w.prod_root + "/cores/a/2026-12-11");
  bool ok = false;
  for(auto &x : f)
    if(x.find("BUY 500@5.0") == 0) ok = true;
  CHECK(ok);
  int cfg = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
    if(r.value("type", "") == "config") cfg++;
  CHECK_EQ(cfg, 1);
}

// F15: a config change at 09:50 then a restart at 11:00: the replay trades the morning on the old settings and the
// rest on the new ones, so the journal is the same as one manager running the whole day
TEST(manager_restart_replays_a_config_change) {
  World one("mg_rcfg1"), two("mg_rcfg2");
  auto edit = [](World &w) {
    J j;
    read_json(w.prod_root + "/cores/a/core.json", j);
    j["settings"]["max_risk_per_trade"] = 100;
    std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
  };
  {
    SipManager m(one.opts());
    run(m, one, 4 * 60, 9 * 60 + 50);
    edit(one);
    run(m, one, 9 * 60 + 51, 20 * 60 + 5);
  }
  {
    SipManager m(two.opts());
    run(m, two, 4 * 60, 9 * 60 + 50);
    edit(two);
    run(m, two, 9 * 60 + 51, 11 * 60);
  }
  {
    SipManager m(two.opts());
    run(m, two, 11 * 60 + 1, 20 * 60 + 5);
  }
  CHECK(!one.journal().empty());
  CHECK(one.journal() == two.journal());
}

// A38: a model change to simple_rules at 08:00 (flat, before any row) runs the new model from the next cycle
TEST(manager_switches_model_in_the_day) {
  World w("mg_model");
  SipManager m(w.opts());
  run(m, w, 4 * 60, 8 * 60);
  J j;
  read_json(w.prod_root + "/cores/a/core.json", j);
  j["model"] = "simple_rules";
  for(const std::string &k : simple_owned_keys()) j["settings"].erase(k);
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
  run(m, w, 8 * 60 + 1, 20 * 60 + 5);
  bool now = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
    if(r.value("type", "") == "config" && r.dump().find("model now simple_rules") != std::string::npos) now = true;
  CHECK(now);
  CHECK(m.days().at("a")->strategy && m.days().at("a")->strategy->name() != std::string("sip_rules"));
}

TEST(manager_ignores_rows_for_another_day) {
  World w("mg_sday");
  w.plan("Ticker,Session_Day,Buy_Start,Stop_Exit,Sell_Target_1,Sell_Target_2,Direction\n"
         "AAA,2026-12-14,10.00,9.50,11.00,12.00,Bullish\nBBB,2026-12-11,5.00,4.80,5.60,5.60,Bullish\n");
  SipManager m(w.opts());
  for(int mm = 4 * 60; mm <= 11 * 60; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  std::vector<std::string> f = scen::fills(w.prod_root + "/cores/a/2026-12-11");
  CHECK(f.size() == 1 && f[0].find("BUY 1250@5.0") == 0);   // only BBB (12/11); AAA's row is for 12/14
}

TEST(manager_skips_a_holiday) {
  World w("mg_hol");
  SipManager m(w.opts());
  cal::Date xmas;
  cal::parse_date("2026-12-25", xmas);
  m.cycle(cal::from_et(xmas, 10 * 60));
  CHECK(m.days().empty());
}

// A123: the manager publishes what the day cores hold and work (var/cores/day_symbols.json, day_symbols/1) for the
// market feed: AAA (bought 09:35, its stop and target working) is listed while held; after the 15:55 flatten the core
// holds nothing and the list is empty
TEST(manager_publishes_day_core_symbols) {
  World w("mg_daysyms");
  SipManager m(w.opts());
  run(m, w, 4 * 60, 9 * 60 + 40);
  J j;
  CHECK(read_json(day_symbols_path(w.prod_root), j));
  CHECK_EQ(j.value("schema", ""), std::string("day_symbols/1"));
  CHECK(j["symbols"] == J::array({"AAA"}));
  CHECK(j["cores"]["a"] == J::array({"AAA"}));
  run(m, w, 9 * 60 + 41, 16 * 60 + 5);
  CHECK(read_json(day_symbols_path(w.prod_root), j));
  CHECK(j["symbols"].empty());
}

// HALT (osa broker halt) holds every core's new entries, virtual cores too, from the time it was set: BBB (seen at
// 10:00) is not bought under a HALT set at 09:50; AAA, bought at 09:35 before it, keeps its stop and target. A restart
// after the HALT rebuilds the same journal (the HALT applies from its own time, not from the restart). (Outside review
// 2026-12-15, finding 5: the HALT file was read only by the PROD venue's LiveGuard.)
TEST(manager_halt_holds_virtual_entries) {
  World one("mg_halt_one"), two("mg_halt_two");
  for(World *w : {&one, &two}) {
    std::string err;
    CHECK(set_halt(w->prod_root, "test", cal::from_et(scen::day(), 9 * 60 + 50), err));
  }
  {
    SipManager m(one.opts());
    run(m, one, 4 * 60, 11 * 60);
  }
  std::vector<std::string> f = scen::fills(one.prod_root + "/cores/a/2026-12-11");
  CHECK(!f.empty() && f[0] == "BUY 500@10.0 b1");   // before the HALT
  for(auto &x : f) CHECK(x.find("BUY 1250@5.0") != 0);   // BBB: held by the HALT
  CHECK(one.journal().find("HALT") != std::string::npos);
  {
    SipManager m(two.opts());
    run(m, two, 4 * 60, 10 * 60 + 10);
  }
  {
    SipManager m(two.opts());
    run(m, two, 10 * 60 + 11, 11 * 60);
  }
  CHECK(one.journal() == two.journal());
}

// A141: an AI reply with null fields (here "side", "entry" and "cancel_all", recorded in inputs.jsonl as the manager
// keeps every reply) is applied, not thrown on: the plan buys AAA. Before, the throw aborted the manager, and every
// restart replayed the same reply and aborted again.
TEST(manager_ai_plan_with_null_fields_is_traded) {
  AiCarry c("mg_ai_null");
  fs::remove(c.w.prod_root + "/cores/b/2026-12-11/inputs.jsonl");
  J plan{{"schema", "trade_plan/1"},
         {"cancel_all", nullptr},
         {"side", nullptr},
         {"entries", J::array({J{{"ticker", "AAA"}, {"buy", 10.00}, {"stop", 9.00}, {"target", 12.00}, {"shares", 100},
                                 {"side", nullptr}, {"entry", nullptr}}})}};
  append_jsonl(c.w.prod_root + "/cores/b/2026-12-11/inputs.jsonl",
               J{{"type", "ai"}, {"t", cal::from_et(scen::day(), 241)}, {"ok", true}, {"fresh", true}, {"decision", plan}, {"cost_usd", 0.0}, {"error", ""}});
  cal::Date d1{2026, 12, 11};
  {
    SipManager m(c.w.opts());
    c.run(m, d1, 4 * 60, 11 * 60);
  }
  {
    SipManager m(c.w.opts());   // a restart replays the same reply
    c.run(m, d1, 11 * 60 + 1, 20 * 60 + 5);
  }
  std::vector<std::string> f = scen::fills(c.w.prod_root + "/cores/b/2026-12-11");
  CHECK(f.size() == 1 && f[0].find("BUY 100@10.0") == 0);
  J s;
  CHECK(read_json(c.w.prod_root + "/cores/b/2026-12-11/summary.json", s));
}

// A141 / A268: a core whose day throws (here a damaged inputs.jsonl record its replay meets every time) never stops the
// process or the other cores (core a trades its whole day; the ready marker is not written: b did not finish). A268:
// nor b for the day: its entries are held and its day is tried again after 1, 2, 5, then every 15 minutes; each
// failure is alerted (a repeat of the same error at the 15 minute tries once an hour), and the status says so.
TEST(manager_a_core_that_throws_is_stopped_alone) {
  World w("mg_throw");
  J j;
  read_json(w.prod_root + "/cores/a/core.json", j);
  j["name"] = "b";
  fs::create_directories(w.prod_root + "/cores/b/2026-12-11");
  std::ofstream(w.prod_root + "/cores/b/core.json") << j.dump(2);
  append_jsonl(w.prod_root + "/cores/b/2026-12-11/inputs.jsonl", J{{"type", "minute"}, {"m", "bad"}, {"bars", J::array()}, {"rows", J::array()}});
  SipManager m(w.opts());
  bool threw = false;
  try {
    run(m, w, 4 * 60, 20 * 60 + 5);
  } catch(...) {
    threw = true;
  }
  CHECK(!threw);
  J s;
  CHECK(read_json(w.prod_root + "/cores/a/2026-12-11/summary.json", s));
  CHECK_EQ(s["round_trips"].get<int>(), 2);
  CHECK(!fs::exists(w.prod_root + "/cores/b/2026-12-11/summary.json"));
  CHECK(!fs::exists(w.prod_root + "/var/ready/full_virtual_session.ok"));
  int alerts = 0, first = 0;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl")) {
    std::string k = r.value("key", "");
    if(k.rfind("core_exception:b:2026-12-11", 0) == 0) alerts++;
    if(k == "core_exception:b:2026-12-11") first++;
  }
  CHECK_EQ(first, 1);
  // tried at 04:00, 04:01 (+1), 04:03 (+2), 04:08 (+5), then every 15 minutes to 20:05: 4 + 64 tries; alerted 4 +
  // one an hour (16)
  CHECK(alerts >= 15 && alerts <= 24);
  J st = m.status(cal::from_et(scen::day(), 20 * 60 + 6));
  bool flagged = false;
  for(const J &f : st["health"]["flags"])
    if(f.get<std::string>().rfind("core b: error (", 0) == 0 &&
       f.get<std::string>().find("the day's start failed") != std::string::npos &&
       f.get<std::string>().find("new entries held") != std::string::npos)
      flagged = true;
  CHECK(flagged);
}

// A268: entries held by an error replay as held from that minute (the minute that threw is replayed with them held),
// and a manager started again tries the entries again at once. Day a to 09:59; then an error's record at 09:59
// (entries held); a new manager from 10:00: the day replays held, is released at 10:00, and AAA is bought as in a day
// with no error. The DayRunner: held, the rows go by while the positions keep their exits.
TEST(a268_held_entries_replay_and_a_restart_tries_again) {
  World one("mg_a268a"), two("mg_a268b");
  {
    SipManager m(one.opts());
    run(m, one, 4 * 60, 12 * 60);
  }
  {
    SipManager m(two.opts());
    run(m, two, 4 * 60, 9 * 60 + 45);   // past the open: its minute re-offers the pre-market rows (medium 1), and a
  }                                       // minute replayed held would differ from it by design
  std::string in = two.prod_root + "/cores/a/2026-12-11/inputs.jsonl";
  int last = 240;
  for(const J &r : read_jsonl(in))
    if(r.value("type", "") == "minute") last = r["m"].get<int>();
  append_jsonl(in, J{{"type", "entries_held"}, {"held", true}, {"m", last}, {"why", "trading failed: test"}});
  {
    SipManager m(two.opts());
    run(m, two, 9 * 60 + 46, 12 * 60);
  }
  CHECK(!scen::fills(one.prod_root + "/cores/a/2026-12-11").empty());
  CHECK(scen::fills(one.prod_root + "/cores/a/2026-12-11") == scen::fills(two.prod_root + "/cores/a/2026-12-11"));
  int held = 0, released = 0;
  for(const J &r : read_jsonl(two.prod_root + "/cores/a/2026-12-11/decisions.jsonl"))
    if(r.value("type", "") == "entries_held") (r.value("held", false) ? held : released)++;
  CHECK_EQ(held, 1);
  CHECK_EQ(released, 1);
  int rec = 0;
  for(const J &r : read_jsonl(in))
    if(r.value("type", "") == "entries_held" && !r.value("held", true)) rec++;
  CHECK_EQ(rec, 1);   // the release is recorded: a later restart replays it
}

// A144: a manager down across a day's end never finished that day. The next run finishes it first, from its
// inputs.jsonl (replayed to the minute the old run reached, then the day end), so an AI core's overnight position is
// carried in: day 1 stopped at 11:00, the manager started again on day 2 at 04:00, gives the same day 2 journal as a
// manager that ran both days whole.
TEST(manager_finishes_an_earlier_day_left_unfinished) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  AiCarry one("mg_late1"), two("mg_late2");
  {
    SipManager m(one.w.opts());
    one.run(m, d1, 4 * 60, 20 * 60 + 5);
    one.run(m, d2, 4 * 60, 20 * 60 + 5);
  }
  {
    SipManager m(two.w.opts());
    two.run(m, d1, 4 * 60, 11 * 60);   // down from 11:00 on day 1 ...
  }
  CHECK(!fs::exists(two.w.prod_root + "/cores/b/2026-12-11/summary.json"));
  {
    SipManager m(two.w.opts());        // ... until day 2
    two.run(m, d2, 4 * 60, 20 * 60 + 5);
  }
  J s1;
  CHECK(read_json(two.w.prod_root + "/cores/b/2026-12-11/summary.json", s1));
  CHECK(s1["carried"].size() == 1 && s1["carried"][0]["symbol"] == "AAA" && s1["carried"][0]["qty"] == 100);
  CHECK(!one.journal("2026-12-14").empty());
  CHECK(one.journal("2026-12-14") == two.journal("2026-12-14"));
  int late = 0;
  for(const J &r : read_jsonl(two.w.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "") == "late_finish:b:2026-12-11") late++;
  CHECK_EQ(late, 1);
}

// A165: a hung AI CLI never holds the manager. Core a (rules) and core b (live) in one manager; the fake
// the fake AI CLI ignores SIGTERM and never answers. A whole simulated day runs in a few seconds of real time, every cycle
// returns quickly, core a trades exactly as it does alone, and b logs its calls as timed out / stopped, not its plans.
// A246: the time bounds are backstops far under what a waiting cycle would take (the 30 s call limit, then for ever
// after SIGTERM), wide enough for a loaded machine (a 2 s bound is machine speed, not behavior).
TEST(manager_rules_core_trades_while_claude_hangs) {
  World w("mg_hang");
  std::string bin = osa_test::scratch("mg_hang_bin");
  std::ofstream(bin + "/ai_cli") << "#!/bin/sh\ntrap '' TERM\nwhile :; do sleep 1; done\n";
  fs::permissions(bin + "/ai_cli", fs::perms::owner_all);
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", j);
  j["name"] = "b";
  j["osa_core"] = "x";
  j["enabled"] = true;
  j["ai"]["backend"] = "live";
  j["ai"]["timeout_sec"] = 30;
  j["ai"]["memory"] = false;
  fs::create_directories(w.prod_root + "/cores/b");
  std::ofstream(w.prod_root + "/cores/b/core.json") << j.dump(2);
  std::string old_path = std::getenv("PATH") ? std::getenv("PATH") : "";
  ::setenv("PATH", (bin + ":" + old_path).c_str(), 1);
  ::setenv("OSA_AI_CLI", "ai_cli", 1);   // the fake on PATH
  double worst = 0;
  auto t0 = std::chrono::steady_clock::now();
  {
    SipManager m(w.opts());
    for(int mm = 4 * 60; mm <= 20 * 60 + 5; mm++) {
      if(mm == 10 * 60) w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n");
      auto c0 = std::chrono::steady_clock::now();
      m.cycle(cal::from_et(scen::day(), mm) + 30);
      worst = std::max(worst, std::chrono::duration<double>(std::chrono::steady_clock::now() - c0).count());
    }
  }
  double total = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  ::setenv("PATH", old_path.c_str(), 1);
  ::unsetenv("OSA_AI_CLI");
  CHECK(worst < 15.0);   // before A165 the first call held the cycle for timeout_sec, and for ever after SIGTERM
  CHECK(total < 240.0);   // the day's calls (every 7 minutes) each held for the 30 s limit would take far longer
  std::vector<std::string> f = scen::fills(w.prod_root + "/cores/a/2026-12-11");
  CHECK(!f.empty() && f[0] == "BUY 500@10.0 b1");   // core a: the same day as manager_trades_a_live_day
  bool bbb = false;
  for(auto &x : f)
    if(x.find("BUY 1250@5.0") == 0) bbb = true;
  CHECK(bbb);
  int starts = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/b/2026-12-11/inputs.jsonl"))
    if(r.value("type", "") == "ai_start") starts++;
  CHECK(starts >= 1);
  CHECK(scen::fills(w.prod_root + "/cores/b/2026-12-11").empty());
}

// A185: a restart replays the plan rows with every field the cores read. The core here uses the ported switches
// (stop_tiers on ATR_Pct, target_mode realistic on Resistance / Session_High, the sub-$1 volume floor on
// Reference_Price), so a replay without those fields trades other stops and targets. Restarted at 10:20 (AAA
// bought with its tiered stop, its realistic target working) and again at 10:45: the same journal as one run.
TEST(manager_restart_replays_the_switch_fields_of_the_rows) {
  const char *hdr = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction,"
                    "ATR_Pct,ATR_14,Resistance,Session_High,Reference_Price\n";
  auto setup = [&](World &w) {
    J j;
    read_json(w.prod_root + "/cores/a/core.json", j);
    j["settings"]["stop_tiers"] = "3,7,10";
    j["settings"]["target_mode"] = "realistic";
    j["settings"]["sub1_min_dollar_volume"] = 250000;
    std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
    w.plan(std::string(hdr) + "AAA,10.00,,9.50,12.00,13.00,2,50,Bullish,12.0,1.2,10.80,10.90,9.90\n");
  };
  World one("mg_sw_one"), two("mg_sw_two");
  setup(one);
  setup(two);
  auto runs = [&](SipManager &m, World &w, int from, int to) {
    for(int mm = from; mm <= to; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  };
  {
    SipManager m(one.opts());
    runs(m, one, 4 * 60, 20 * 60 + 5);
  }
  for(auto span : {std::make_pair(4 * 60, 10 * 60 + 20), std::make_pair(10 * 60 + 21, 10 * 60 + 45),
                   std::make_pair(10 * 60 + 46, 20 * 60 + 5)}) {
    SipManager m(two.opts());
    runs(m, two, span.first, span.second);
  }
  CHECK(!one.journal().empty());
  CHECK(one.journal() == two.journal());
  // a replay that matches leaves no alert and no kept copy (A186)
  for(const J &r : read_jsonl(two.prod_root + "/var/alerts.jsonl"))
    CHECK(r.value("key", "").rfind("replay_diverged", 0) != 0);
  std::string rs = two.prod_root + "/cores/a/2026-12-11/restarts";
  if(fs::exists(rs))
    for(auto &e : fs::directory_iterator(rs)) CHECK(e.path().filename().string().rfind("journal_", 0) != 0);
  // the switches were used: the tiered stop (7% under 10.00 = 9.30) and the realistic target 10.80
  bool tier = false, target = false;
  for(const J &r : read_jsonl(one.prod_root + "/cores/a/2026-12-11/journal.jsonl")) {
    if(r.value("type", "") != "order") continue;
    if(r.value("purpose", "") == "stop" && r.value("stop", Px(0)) == px(9.30)) tier = true;
    if(r.value("purpose", "") == "target" && r.value("limit", Px(0)) == px(10.80)) target = true;
  }
  CHECK(tier);
  CHECK(target);
}

// A186 / A187: a restart whose replay differs from the journal it replaces (here: the switch fields are taken out of
// the recorded rows, as in a record written before A185) is alerted (replay_diverged) and the previous journal
// stands: the fills already made are the same as the run that never restarted, the held AAA keeps its tiered stop
// (placed again), and the day goes on to its end. With OSA_PIN_REPLAY=0 the replay's other fills stand.
TEST(manager_restart_that_diverges_keeps_the_journal_it_replaced) {
  const char *hdr = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction,"
                    "ATR_Pct,ATR_14,Resistance,Session_High,Reference_Price\n";
  auto setup = [&](World &w) {
    J j;
    read_json(w.prod_root + "/cores/a/core.json", j);
    j["settings"]["stop_tiers"] = "3,7,10";
    j["settings"]["target_mode"] = "realistic";
    std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
    w.plan(std::string(hdr) + "AAA,10.00,,9.50,12.00,13.00,2,50,Bullish,12.0,1.2,10.80,10.90,9.90\n");
  };
  auto runs = [&](SipManager &m, int from, int to) {
    for(int mm = from; mm <= to; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  };
  auto strip = [&](World &w) {   // the recorded rows lose the switch fields
    std::string p = w.prod_root + "/cores/a/2026-12-11/inputs.jsonl", out;
    for(J r : read_jsonl(p)) {
      if(r.value("type", "") == "minute")
        for(J &x : r["rows"])
          for(const char *k : {"atr_pct", "atr14", "resistance", "session_high", "reference_price"}) x.erase(k);
      out += r.dump() + "\n";
    }
    std::ofstream(p) << out;
  };
  auto fills_to = [&](World &w, const std::string &until) {
    std::vector<std::string> v;
    for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
      if(r.value("type", "") == "fill" && json_text(r, "time") <= until)
        v.push_back(json_text(r, "time") + " " + json_text(r, "side") + " " + std::to_string(r.value("qty", 0)) + "@" +
                    std::to_string(r.value("price", Px(0))));
    return v;
  };
  World one("mg_pin_one"), two("mg_pin_two"), three("mg_pin_three");
  for(World *w : {&one, &two, &three}) setup(*w);
  {
    SipManager m(one.opts());
    runs(m, 4 * 60, 20 * 60 + 5);
  }
  for(World *w : {&two, &three}) {
    SipManager m(w->opts());
    runs(m, 4 * 60, 10 * 60 + 20);
  }
  std::vector<std::string> want = fills_to(one, "2026-12-11T10:20:00");
  CHECK(!want.empty());
  CHECK(fills_to(two, "2026-12-11T10:20:00") == want);
  strip(two);
  strip(three);
  {
    SipManager m(two.opts());
    runs(m, 10 * 60 + 21, 20 * 60 + 5);
  }
  CHECK(fills_to(two, "2026-12-11T10:20:00") == want);   // the fills already made stand
  int diverged = 0;
  for(const J &r : read_jsonl(two.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "").rfind("replay_diverged:a:2026-12-11", 0) == 0) diverged++;
  CHECK_EQ(diverged, 1);
  bool pinned = false, stop_again = false, summary = false;
  for(const J &r : read_jsonl(two.prod_root + "/cores/a/2026-12-11/journal.jsonl")) {
    if(r.value("type", "") == "replay_pinned") pinned = true;
    // the exits placed again by the pin carry the restart's minute (10:19), after the 09:36 entry's own
    if(json_text(r, "time") >= "2026-12-11T10:19:00" && r.value("type", "") == "order" && r.value("purpose", "") == "stop" && r.value("stop", Px(0)) == px(9.30)) stop_again = true;
  }
  J s;
  summary = read_json(two.prod_root + "/cores/a/2026-12-11/summary.json", s);
  int journal_fills = 0;   // A451: the summary counts the fills that stand, not the replay's
  for(const J &r : read_jsonl(two.prod_root + "/cores/a/2026-12-11/journal.jsonl")) journal_fills += r.value("type", "") == "fill";
  CHECK_EQ(s.value("fills", -1), journal_fills);
  CHECK(pinned);
  CHECK(stop_again);
  CHECK(summary);
  CHECK(fs::exists(two.prod_root + "/cores/a/2026-12-11/restarts"));
  // the decisions before the restart stand too, with the replay_diverged record after them
  std::vector<J> dec_two = read_jsonl(two.prod_root + "/cores/a/2026-12-11/decisions.jsonl"),
                 dec_one = read_jsonl(one.prod_root + "/cores/a/2026-12-11/decisions.jsonl");
  bool rd = false;
  size_t same = 0;
  for(const J &r : dec_two) {
    if(r.value("type", "") == "replay_diverged") rd = true;
    if(!rd && same < dec_one.size() && r == dec_one[same]) same++;
  }
  CHECK(rd);
  CHECK(same > 0);
  // not pinned: the replay without the fields trades other fills
  ::setenv("OSA_PIN_REPLAY", "0", 1);
  {
    SipManager m(three.opts());
    runs(m, 10 * 60 + 21, 10 * 60 + 25);
  }
  ::unsetenv("OSA_PIN_REPLAY");
  CHECK(fills_to(three, "2026-12-11T10:20:00") != want);
}

// 12/23: a restart whose replay is discarded (the journal it replaced pinned) leaves the trade store as it was: the
// replay's closed trades were held in memory and dropped (before, 26 trades that never happened were stored). The
// replay here closes AAA again (the store lost its record, and the journal has a row the replay does not write).
TEST(pinned_restart_leaves_the_trade_store_unchanged) {
  const char *hdr = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction,"
                    "ATR_Pct,ATR_14,Resistance,Session_High,Reference_Price\n";
  World w("mg_pin_store");
  {
    J j;
    read_json(w.prod_root + "/cores/a/core.json", j);
    j["settings"]["stop_tiers"] = "3,7,10";
    j["settings"]["target_mode"] = "realistic";
    std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
    w.plan(std::string(hdr) + "AAA,10.00,,9.50,12.00,13.00,2,50,Bullish,12.0,1.2,10.80,10.90,9.90\n");
  }
  auto store = [&]() {
    std::vector<std::string> v;
    TradeMemory m(w.prod_root + "/memory/trades.jsonl");
    for(const TradeRecord &r : m.records()) v.push_back(r.to_json().dump());
    return v;
  };
  {
    SipManager m(w.opts());
    for(int mm = 4 * 60; mm <= 15 * 60; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
  CHECK_EQ(store().size(), static_cast<size_t>(1));   // AAA's round trip, stored when it closed
  // the store loses it, and the journal gets a row the replay will not write: the replay (the same inputs) closes AAA
  // again and differs from the journal, which is pinned. Before the fix the replay's AAA was written back.
  fs::remove(w.prod_root + "/memory/trades.jsonl");
  std::vector<std::string> before = store();
  CHECK(before.empty());
  {
    std::ofstream j(w.prod_root + "/cores/a/2026-12-11/journal.jsonl", std::ios::app);
    j << J{{"type", "test_marker"}, {"time", "2026-12-11T14:59:00"}}.dump() << "\n";
  }
  {
    SipManager m(w.opts());
    m.cycle(cal::from_et(scen::day(), 15 * 60 + 1) + 30);
  }
  bool pinned = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl")) pinned = pinned || r.value("type", "") == "replay_pinned";
  CHECK(pinned);
  int replay_closes = 0;   // the discarded replay did close AAA: the store must not hold it
  for(auto &e : fs::directory_iterator(w.prod_root + "/cores/a/2026-12-11/restarts"))
    if(e.path().filename().string().rfind("replay_", 0) == 0)
      for(const J &r : read_jsonl(e.path().string()))
        if(r.value("type", "") == "fill" && r.value("side", "") == "SELL") replay_closes++;
  CHECK(replay_closes > 0);
  CHECK(store() == before);
}

// A283: a restart never rewrites the journal's past rows. A binary change can replay the day to the same fills with
// other rows (12/23: a new entry rule dropped the order/cancel cycles of the old binary): the journal it replaces
// stands byte for byte as the prefix of the day's journal (pinned), the replay is kept beside it, and the alert is a
// warning (the same fills). Here the old binary's journal has a row the replay does not write (a refusal after its first row).
TEST(a283_a_restart_keeps_the_journal_prefix_byte_identical) {
  const char *hdr = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n";
  World w("mg_a283");
  w.plan(std::string(hdr) + "AAA,10.00,,9.50,12.00,13.00,2,50,Bullish\n");
  auto runs = [&](SipManager &m, int from, int to) {
    for(int mm = from; mm <= to; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  };
  {
    SipManager m(w.opts());
    runs(m, 4 * 60, 10 * 60 + 20);
  }
  std::string jp = w.prod_root + "/cores/a/2026-12-11/journal.jsonl", before;
  CHECK(read_text(jp, before));
  CHECK(before.find("\"type\":\"fill\"") != std::string::npos);
  {   // the old binary's extra row, in time order
    std::string out;
    bool put = false;
    for(const J &r : read_jsonl(jp)) {
      out += r.dump() + "\n";
      if(!put) {   // after the first row, at its time
        out += J{{"purpose", "entry"}, {"qty", 100}, {"reason", "an old binary's refusal"}, {"side", "BUY"}, {"symbol", "ZZZ"},
                 {"time", json_text(r, "time")}, {"type", "refused"}}.dump() + "\n";
        put = true;
      }
    }
    CHECK(put);
    atomic_write(jp, out);
    before = out;
  }
  {
    SipManager m(w.opts());
    runs(m, 10 * 60 + 21, 10 * 60 + 30);
  }
  std::string after;
  CHECK(read_text(jp, after));
  CHECK(after.size() >= before.size());
  CHECK(after.compare(0, before.size(), before) == 0);   // the past rows, byte for byte
  int warn = 0;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "").rfind("replay_diverged:a:2026-12-11", 0) == 0) {
      warn++;
      CHECK_EQ(r.value("level", ""), std::string("warn"));
      CHECK(r.value("text", "").find("the same fills; rows differ") != std::string::npos);
    }
  CHECK_EQ(warn, 1);
  bool replay_kept = false;
  for(auto &e : fs::directory_iterator(w.prod_root + "/cores/a/2026-12-11/restarts"))
    if(e.path().filename().string().rfind("replay_", 0) == 0) replay_kept = true;
  CHECK(replay_kept);
  // a later restart of the pinned day pins again (the pin's own rows are not replayed): the prefix still holds
  {
    SipManager m(w.opts());
    runs(m, 10 * 60 + 31, 10 * 60 + 32);
  }
  std::string again;
  CHECK(read_text(jp, again));
  CHECK(again.compare(0, after.size(), after) == 0);
}

// ---------------- A258: rows that left the plan list ----------------

// A row waiting in a rules core (max_open_positions, a switch, the drift rule) stops waiting when a new version of the
// plan list no longer has it, and a waiting row takes the list's newest content (the old OSA: the list read every cycle,
// only rows still on it entered). A row whose score, direction or state changed at the same levels is offered again.
TEST(a258_a_row_that_left_the_list_is_not_entered) {
  // BBB (buy 5.30, stop 5.10) waits while its price (5.00) is under its stop; from 10:20 it trades at 5.30. At 10:00
  // the list drops BBB: before A258 the waiting row was entered at 10:20; now it stops waiting.
  auto bbb_bars = [](World &w) {
    J b = J::array();
    for(int m = 9 * 60 + 30; m < 16 * 60; m++) {
      double p = m < 10 * 60 + 20 ? 5.0 : 5.30;
      Ts t = cal::from_et(scen::day(), m);
      char iso[32];
      time_t tt = t;
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      b.push_back(J{{"t", iso}, {"o", p}, {"h", p}, {"l", p}, {"c", p}, {"v", 100}});
    }
    std::ofstream(w.osa + "/var/osa_sip/cache/bars1m/2026-12-11/BBB.json") << b.dump();
  };
  const std::string both = std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.30,,5.10,5.60,5.80,3,60,Bullish\n";
  const std::string aaa = std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\n";
  auto day = [&](World &w, std::vector<std::pair<int, int>> spans) {
    bbb_bars(w);
    w.plan(both);
    for(auto span : spans) {
      SipManager m(w.opts());
      for(int mm = span.first; mm <= span.second; mm++) {
        if(mm == 10 * 60) w.plan(aaa);
        m.cycle(cal::from_et(scen::day(), mm) + 30);
      }
    }
  };
  World w("mg_a258_left");
  day(w, {{4 * 60, 20 * 60 + 5}});
  bool bbb = false, waited = false, dropped = false;
  for(auto &x : scen::fills(w.prod_root + "/cores/a/2026-12-11"))
    if(x.find("BUY") == 0 && x.find("@5.3") != std::string::npos) bbb = true;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/decisions.jsonl")) {
    if(r.value("symbol", "") != "BBB") continue;
    if(r.value("result", "") == "waiting") waited = true;
    if(r.value("result", "") == "dropped") dropped = true;
  }
  CHECK(waited);
  CHECK(dropped);
  CHECK(!bbb);
  // the inputs keep each list version: a restart in the day replays it to the same journal
  World two("mg_a258_left_two");
  day(two, {{4 * 60, 10 * 60 + 15}, {10 * 60 + 16, 20 * 60 + 5}});
  CHECK(!w.journal().empty());
  CHECK(w.journal() == two.journal());
}

TEST(a258_a_changed_row_is_offered_again_and_a_waiting_row_refreshed) {
  World w("mg_a258_changed");
  // AAA at 10.00 with a score under the floor (refused); at 10:00 the same levels with a score over it: entered
  J j;
  read_json(w.prod_root + "/cores/a/core.json", j);
  j["settings"]["min_day_trade_score"] = 40;
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
  w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,30,Bullish\n");
  {
    SipManager m(w.opts());
    for(int mm = 4 * 60; mm <= 20 * 60 + 5; mm++) {
      if(mm == 10 * 60) w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,55,Bullish\n");
      m.cycle(cal::from_et(scen::day(), mm) + 30);
    }
  }
  std::vector<std::string> f = scen::fills(w.prod_root + "/cores/a/2026-12-11");
  CHECK(!f.empty() && f[0].find("BUY") == 0 && f[0].find("@10.0") != std::string::npos);
  // a waiting row takes the list's newest content
  std::map<std::string, PlanRow> pending;
  PlanRow a;
  a.symbol = "AAA";
  a.score = 30;
  pending["AAA"] = a;
  PlanRow b = a;
  b.symbol = "BBB";
  pending["BBB"] = b;
  PlanRow a2 = a;
  a2.score = 70;
  a2.direction = "Bullish";
  std::vector<std::string> gone = apply_plan_list(pending, {a2});
  CHECK((gone == std::vector<std::string>{"BBB"}));
  CHECK_EQ(pending.size(), (size_t)1);
  CHECK_EQ(pending["AAA"].score, 70.0);
  CHECK_EQ(pending["AAA"].direction, std::string("Bullish"));
}

// A282 (review A1): a symbol first read at 10:30 gets the day's closed bars from 04:00 as its history (the strategy's bars), recorded
// in inputs.jsonl ("history") and replayed by a restart. PNY (0.80) traded 50,000 shares a minute 09:30-10:29 ($40,000 a
// minute) and 1,000 a minute from 10:30: before A282 its session dollar volume counted from 10:30 only and the sub-$1
// floor (sub1_min_dollar_volume 250,000) refused it ("under $1: session $ volume ..."); the whole day passes it.
TEST(a282_a_symbol_first_seen_late_has_the_whole_day_bars) {
  auto bars = [](World &w) {
    J b = J::array();
    for(int m = 4 * 60; m < 16 * 60; m++) {
      double p = 0.80;
      double v = m >= 9 * 60 + 30 && m < 10 * 60 + 30 ? 50000 : 1000;
      Ts t = cal::from_et(scen::day(), m);
      char iso[32];
      time_t tt = t;
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      b.push_back(J{{"t", iso}, {"o", p}, {"h", p}, {"l", p}, {"c", p}, {"v", v}});
    }
    std::ofstream(w.osa + "/var/osa_sip/cache/bars1m/2026-12-11/PNY.json") << b.dump();
  };
  const std::string hdr = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction,Reference_Price\n";
  const std::string aaa = hdr + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish,10.00\n";
  const std::string both = aaa + "PNY,0.80,,0.70,0.95,1.10,1.5,60,Bullish,0.80\n";
  auto day = [&](World &w, std::vector<std::pair<int, int>> spans) {
    bars(w);
    w.plan(aaa);
    for(auto span : spans) {
      SipManager m(w.opts());
      for(int mm = span.first; mm <= span.second; mm++) {
        if(mm == 10 * 60 + 30) w.plan(both);
        m.cycle(cal::from_et(scen::day(), mm) + 30);
      }
    }
  };
  World w("mg_a1_history");
  day(w, {{4 * 60, 20 * 60 + 5}});
  bool under1 = false;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/decisions.jsonl"))
    if(r.value("symbol", "") == "PNY" && r.dump().find("under $1") != std::string::npos) under1 = true;
  CHECK(!under1);
  // the history is recorded once, on PNY's first minute: its bars from 04:00 to the minute before it
  int records = 0;
  size_t n = 0;
  Ts first = 0, last = 0;
  int at = -1;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/inputs.jsonl")) {
    if(r.value("type", "") != "minute" || !r.contains("history")) continue;
    bool pny = false;
    for(const J &b : r["history"])
      if(b[0].get<std::string>() == "PNY") {
        pny = true;
        n++;
        Ts t = b[1].get<Ts>();
        if(!first || t < first) first = t;
        last = std::max(last, t);
      }
    if(pny) { records++; at = r["m"].get<int>(); }
  }
  CHECK_EQ(records, 1);
  CHECK_EQ(first, cal::from_et(scen::day(), 4 * 60));
  CHECK_EQ(last, cal::from_et(scen::day(), at - 1));
  CHECK_EQ(n, static_cast<size_t>(at - 4 * 60));
  // a restart in the day replays the history and does not hand it again: the same journal
  World two("mg_a1_history_two");
  day(two, {{4 * 60, 11 * 60}, {11 * 60 + 1, 20 * 60 + 5}});
  CHECK(!w.journal().empty());
  CHECK(w.journal() == two.journal());
}

// A276 (3:B1): the list an extended-hours core trades on the half day (12/24/2026, close 13:00): from 13:00 the post
// session's list (the minute's session is post, as the plan producer's phase), not the regular one until 16:00
TEST(a276_half_day_list_choice_after_the_1300_close) {
  std::string root = osa_test::scratch("mg_a276_lists");
  fs::create_directories(root + "/screeners/sip/reports");
  for(const char *f : {"sip_daytrade_top10.csv", "sip_daytrade_top10_pre.csv", "sip_daytrade_top10_regular.csv",
                       "sip_daytrade_top10_post.csv"})
    std::ofstream(root + "/screeners/sip/reports/" + f) << "Ticker\n";
  cal::Date eve{2026, 12, 24};
  auto list_at = [&](int minute) {
    std::string phase = cal::session_name(cal::session_at(cal::from_et(eve, minute)));
    return fs::path(long_plan_csv(root, phase, true)).filename().string();
  };
  CHECK_EQ(list_at(600), std::string("sip_daytrade_top10_regular.csv"));
  CHECK_EQ(list_at(779), std::string("sip_daytrade_top10_regular.csv"));
  CHECK_EQ(list_at(780), std::string("sip_daytrade_top10_post.csv"));
  CHECK_EQ(list_at(900), std::string("sip_daytrade_top10_post.csv"));
  CHECK_EQ(list_at(1019), std::string("sip_daytrade_top10_post.csv"));
  CHECK_EQ(list_at(1020), std::string("sip_daytrade_top10.csv"));   // after 17:00: closed, the blended list
  // a post list for the half day is traded in its post session; the next day's rows (Session_Day) are not
  PlanRow a, b;
  a.symbol = "AAA"; a.session_phase = "post"; a.session_day = "2026-12-24";
  b.symbol = "BBB"; b.session_phase = "post"; b.session_day = "2026-12-26";
  std::vector<PlanRow> rows = session_list_rows({a, b}, "post", "2026-12-24");
  CHECK_EQ(rows.size(), (size_t)1);
  CHECK_EQ(rows[0].symbol, std::string("AAA"));
}

// A258 replay: the recorded days of 12/21 and 12/22 (cores/<core>/<day>/inputs.jsonl as traded) with the archived
// blended plan lists (screeners/sip/reports/archive, 194 versions a day, stamped with their write time) handed to the
// minutes as LiveSource::take_list does (fixtures/plan_lists_2026-12-22/day.tar.xz; tools: the A258 notes). Without the
// lists the replay enters the 9 rows that had left the list (the old OSA would not have); with them, none of the 9.
namespace {
struct A258Day {
  const char *core, *day;
  std::vector<std::string> off;   // the fills of rows on neither of the two newest lists
};
std::string a258_root() {
  static std::string root;
  if(root.empty()) {
    root = osa_test::scratch("a258_fixture");
    std::string cmd = "tar -C '" + root + "' -xJf '" + std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/plan_lists_2026-12-22/day.tar.xz'";
    CHECK_EQ(std::system(cmd.c_str()), 0);
  }
  return root;
}
// the day replayed by a manager started after its end; with_lists false: the "list" fields left out (the day as it
// traded). off_list: entry orders placed at a minute whose list (the one in effect) did not have the symbol.
struct A258Run {
  std::set<std::string> filled;
  int orders = 0, off_list = 0, cancels = 0;
};
A258Run a258_entries(const A258Day &d, bool with_lists, const std::string &tag) {
  std::string root = a258_root(), prod_root = osa_test::scratch(std::string("a258_") + d.core + "_" + d.day + "_" + tag),
              osa = prod_root + "_osa";
  fs::create_directories(prod_root + "/cores/" + d.core + "/" + d.day);
  fs::create_directories(osa);
  std::string src = root + "/" + d.core + "_" + d.day;
  // the days were traded before A285: its old rules, in core.json and in the recorded configs the replay trades on
  // (the A285 tests cover the new ones)
  auto before_a285 = [](J &cj) {
    if(!cj.is_object()) return;
    cj["settings"]["reenter_after_unfilled"] = false;
    cj["settings"]["refuse_mixed_direction"] = true;
    cj["settings"]["liquidity_floor_refuse"] = true;
    cj["settings"]["short_limit_band_pct"] = 10;
    cj["prod_regime_filter"] = "enforce";
  };
  {
    J cj;
    read_json(src + "/core.json", cj);
    before_a285(cj);
    std::ofstream(prod_root + "/cores/" + d.core + "/core.json") << cj.dump(2);
  }
  std::ofstream out(prod_root + "/cores/" + d.core + "/" + d.day + "/inputs.jsonl");
  cal::Date day;
  CHECK(cal::parse_date(d.day, day));
  std::map<int, std::set<std::string>> listed;   // minute -> the list in effect from it on
  bool first = true;
  for(J r : read_jsonl(src + "/inputs.jsonl")) {
    if((r.value("type", "") == "config_start" || r.value("type", "") == "config") && r.contains("core")) before_a285(r["core"]);
    if(r.value("type", "") == "minute" && first && !r.contains("list_file")) {
      // no list written yet at the day's first minute (public: its pre list is written at 04:00:03): LiveSource reads
      // none, so the core has none (the as-traded rows of that minute came from the blended list)
      listed[r.value("m", 0)] = {};
      if(with_lists) r["list"] = J::array();
    }
    if(r.value("type", "") == "minute") first = false;
    if(r.contains("list_file")) {
      std::string name = r["list_file"].get<std::string>(), phase = r.value("list_phase", std::string("regular")), text;
      r.erase("list_file");
      r.erase("list_phase");
      std::vector<PlanRow> rows;
      std::string file = root + "/lists/" + name;
      if(!name.empty() && read_text(file, text)) {
        Ts stamp = static_cast<Ts>(fs::last_write_time(file).time_since_epoch().count() / 1000000000LL);
        rows = session_list_rows(parse_plan_csv(text, stamp), phase, d.day);   // as LiveSource (A258)
      }
      std::set<std::string> syms;
      for(const PlanRow &p : rows) syms.insert(p.symbol);
      listed[r.value("m", 0)] = syms;
      if(with_lists) r["list"] = plan_rows_json(rows);
    }
    out << r.dump() << "\n";
  }
  out.close();
  ManagerOptions o;
  o.prod_data = prod_root;
  o.osa_data = osa;
  o.repo = OSA_BUILD_REPO;
  o.run_jobs = false;
  o.memory = false;
  o.scoring = false;
  {
    SipManager m(o);
    m.cycle(cal::from_et(day, 20 * 60 + 5));
  }
  A258Run run;
  Ts midnight = cal::from_et(day, 0);
  for(const J &r : read_jsonl(prod_root + "/cores/" + d.core + "/" + d.day + "/journal.jsonl")) {
    if(r.value("type", "") == "fill" && r.value("purpose", "") == "entry" && r.value("side", "") == "BUY")
      run.filled.insert(r.value("symbol", ""));
    if(r.value("type", "") == "cancel" || r.value("type", "") == "cancelled") run.cancels++;
    if(r.value("type", "") == "order" && r.value("purpose", "") == "entry" && r.value("side", "") == "BUY") {
      run.orders++;
      int m = static_cast<int>((r.value("placed", Ts(0)) - midnight) / 60) - 1;   // placed at the minute's end
      auto it = listed.upper_bound(m);
      bool on = it != listed.begin() && std::prev(it)->second.count(r.value("symbol", ""));
      if(!on) {
        run.off_list++;
        if(with_lists) std::fprintf(stderr, "a258: %s %s %s entry placed off the list (minute %d)\n", d.core, d.day, r.value("symbol", "").c_str(), m);
      }
    }
  }
  return run;
}
}  // namespace

// A258 on the recorded days 12/21 and 12/22 (public: extended hours, its session lists; open_momentum: the blended
// list), every list version the core's own root archived, due as LiveSource reads them. As the days traded (no list),
// the 9 rows on neither newest list filled; with the lists, no entry is ever placed for a symbol off the list in
// effect, and a working entry is never placed again at the list's new levels (fewer cancels). XE and MOBX (12/21
// public) were placed while listed: the old OSA also kept a working buy whose row left the list, so they may still fill.
TEST(a258_replay_of_12_21_and_12_22_enters_none_of_the_9_rows_off_the_list) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The deposits record against core.json: a record that adds up to virtual_cash says nothing; one that does not is
// alerted once a day (a warning; the core trades on). The live 12/23 case: public at 82,500 = 25,000 + 57,500.
TEST(manager_cash_flows_record_disagreeing_with_virtual_cash_is_alerted_once) {
  World w("mg_cash_flows");
  J j;
  read_json(w.prod_root + "/cores/a/core.json", j);
  j["settings"]["virtual_cash"] = 82500;
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
  fs::create_directories(w.prod_root + "/cores/a/etc");
  std::ofstream(w.prod_root + "/cores/a/etc/cash_flows.json")
      << R"({"schema": "cash_flows/1", "starting_cash": 25000, "flows": [{"day": "2026-12-11", "amount": 57500}]})";
  auto count = [&] {
    int n = 0;
    for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl")) n += r.value("key", "").rfind("cash_flows:a:", 0) == 0;
    return n;
  };
  {
    SipManager m(w.opts());
    for(int mm = 9 * 60 + 30; mm <= 9 * 60 + 35; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
  CHECK_EQ(count(), 0);   // 25,000 + 57,500 = 82,500: agrees
  fs::remove_all(w.prod_root + "/cores/a/2026-12-11");
  std::ofstream(w.prod_root + "/cores/a/etc/cash_flows.json")
      << R"({"schema": "cash_flows/1", "starting_cash": 25000, "flows": [{"day": "2026-12-12", "amount": 57500}]})";
  {
    SipManager m(w.opts());
    for(int mm = 9 * 60 + 30; mm <= 9 * 60 + 35; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
  CHECK_EQ(count(), 1);   // the deposit is dated the next day: 25,000 today, not 82,500
  std::string text;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "").rfind("cash_flows:a:", 0) == 0) text = r.value("text", "");
  CHECK(text.find("virtual_cash 82500.00 differs from the deposits record (25000.00 on 2026-12-11)") != std::string::npos);
}

// ---------------- A285: the five rules that refused entries (owner 12/23: "Yes make those too") ----------------

// The live day 12/23 of public and private_rules (their core.json and inputs.jsonl to 09:11, copied from the data root),
// replayed by a manager started after the day's end: once with the old rules (an expired unfilled entry ends the
// ticker's day, "Mixed" refused, the liquidity floor refuses, the short band 10%), once with the new defaults.
struct A285Run {
  int orders = 0, fills = 0, again = 0, mixed = 0, liquidity = 0;
  double realized = 0;
};
static A285Run a285_day(const std::string &core, bool old_rules, const std::string &tag, std::string root = "",
                        const std::string &day = "2026-12-23") {
  static std::string fixture;
  if(root.empty()) {
    if(fixture.empty()) {
      fixture = osa_test::scratch("a285_fixture");
      std::string cmd = "tar -C '" + fixture + "' -xJf '" + std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/trade_more_2026-12-23/day.tar.xz'";
      CHECK_EQ(std::system(cmd.c_str()), 0);
    }
    root = fixture;
  }
  std::string prod_root = osa_test::scratch("a285_" + core + "_" + day + "_" + tag), osa = prod_root + "_osa", src = root + "/" + core + "_" + day;
  fs::create_directories(prod_root + "/cores/" + core + "/" + day);
  fs::create_directories(osa);
  // the rules go into core.json and into every recorded config of the inputs (a restart's replay trades on the
  // recorded config_start / config, not on core.json)
  auto rules = [&](J &j) {
    if(!j.is_object()) return;
    if(old_rules) {
      j["settings"]["reenter_after_unfilled"] = false;
      j["settings"]["refuse_mixed_direction"] = true;
      j["settings"]["liquidity_floor_refuse"] = true;
      j["settings"]["short_limit_band_pct"] = 10;
      j["prod_regime_filter"] = "enforce";
      if(j["settings"].contains("max_limit_drift_pct") && j["settings"]["max_limit_drift_pct"] == 10) j["settings"]["max_limit_drift_pct"] = 5;
    } else {
      j["settings"]["reenter_after_unfilled"] = true;
      j["settings"]["refuse_mixed_direction"] = false;
      j["settings"]["liquidity_floor_refuse"] = false;
      j["settings"]["short_limit_band_pct"] = 15;
      j["prod_regime_filter"] = "shadow";
      if(j["settings"].contains("max_limit_drift_pct") && j["settings"]["max_limit_drift_pct"] == 5) j["settings"]["max_limit_drift_pct"] = 10;
    }
  };
  J j;
  CHECK(read_json(src + "/core.json", j));
  rules(j);
  std::ofstream(prod_root + "/cores/" + core + "/core.json") << j.dump(2);
  {
    std::ofstream in(prod_root + "/cores/" + core + "/" + day + "/inputs.jsonl");
    for(J r : read_jsonl(src + "/inputs.jsonl")) {
      std::string t = r.value("type", "");
      if((t == "config_start" || t == "config") && r.contains("core")) rules(r["core"]);
      in << r.dump() << "\n";
    }
  }
  ManagerOptions o;
  o.prod_data = prod_root;
  o.osa_data = osa;
  o.repo = OSA_BUILD_REPO;
  o.run_jobs = false;
  o.memory = false;
  o.scoring = false;
  cal::Date d;
  CHECK(cal::parse_date(day, d));
  {
    SipManager m(o);
    m.cycle(cal::from_et(d, 20 * 60 + 5));
  }
  A285Run r;
  std::map<long long, std::string> entry_sym;
  std::set<std::string> expired;
  std::string dir = prod_root + "/cores/" + core + "/" + day;
  for(const J &x : read_jsonl(dir + "/journal.jsonl")) {
    std::string t = x.value("type", "");
    if(t == "order" && x.value("purpose", "") == "entry") {
      r.orders++;
      std::string sym = x.value("symbol", "");
      entry_sym[x["id"].get<long long>()] = sym;
      if(expired.count(sym)) r.again++;
    }
    if(t == "cancel" && x.value("why", "").rfind("entry expired", 0) == 0) expired.insert(entry_sym[x["id"].get<long long>()]);
    if(t == "fill") r.fills++;
    if(t == "refused" && x.value("reason", "").rfind("liquidity_floor:", 0) == 0) r.liquidity++;
  }
  for(const J &x : read_jsonl(dir + "/decisions.jsonl"))
    if(x.value("result", "") == "refused" && x.value("why", "").rfind("direction Mixed", 0) == 0) r.mixed++;
  J sum;
  if(read_json(dir + "/summary.json", sum)) r.realized = sum.value("realized", 0.0);
  return r;
}

TEST(a285_the_live_day_of_12_23_with_the_new_rules) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// HIGH 12/23: short_bias could not be pinned (A187 refused a journal with shorts), so the 12:14 restart's replay of the
// day under the RETO clamp re-sized RETO from SHORT 2 to SHORT 64 @ 7.80. The real day (core.json, inputs.jsonl to
// 12:13, the journal the restart replaced): the replay differs (the clamp), the journal is pinned with its shorts, and
// RETO stays SHORT 2 with its cover stop placed again for 2. No replay changes a fill or a position's size.
TEST(pin_keeps_short_positions_short_bias_12_23) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The before/after numbers for the handoff, on copies of whole live days: OSA_A285_REPLAY=<dir> holding
// <core>_<YYYY-MM-DD>/{core.json,inputs.jsonl}. Prints only; nothing runs without the variable (ctest never sets it).
TEST(a285_replay_more_days_when_asked) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A272: the old OSA's kill files stop osa_prod. trading/KILL_paper (the old OSA's paper mode; a virtual core counts as paper), tripped at 09:50
// ET, holds the virtual core's new entries from then as HALT does: AAA (09:35) is bought and keeps its exits, BBB
// (10:00) is not. Said once a day (old_kill:a:<day>). KILL_live does not stop a virtual core, and an old OSA trip whose
// auto_reset_at has passed counts as cleared.
TEST(manager_old_kill_paper_holds_virtual_entries) {
  World one("mg_v1kill_paper"), live("mg_v1kill_live"), reset("mg_v1kill_reset");
  auto trip = [](World &w, const std::string &name, const std::string &extra) {
    fs::create_directories(w.osa + "/trading/alpaca");
    std::ofstream(w.osa + "/trading/" + name) << R"({"reason": "test trip", "category": "manual", "time": "2026-12-11T09:50:00")" + extra + "}";
  };
  trip(one, "KILL_paper", R"(, "auto_reset_at": null)");
  trip(live, "alpaca/KILL_live", "");
  trip(reset, "KILL", R"(, "auto_reset_at": "2026-12-11T04:00:00")");
  for(World *w : {&one, &live, &reset}) {
    SipManager m(w->opts());
    run(m, *w, 4 * 60, 11 * 60);
  }
  std::vector<std::string> f = scen::fills(one.prod_root + "/cores/a/2026-12-11");
  CHECK(!f.empty() && f[0] == "BUY 500@10.0 b1");   // before the trip
  for(auto &x : f) CHECK(x.find("BUY 1250@5.0") != 0);   // BBB: held by the old OSA's KILL_paper
  int said = 0;
  std::string text;
  for(const J &r : read_jsonl(one.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "") == "old_kill:a:2026-12-11") said++, text = r.value("text", "");
  CHECK_EQ(said, 1);
  CHECK(text.find("KILL_paper") != std::string::npos && text.find("test trip") != std::string::npos);
  for(World *w : {&live, &reset}) {   // not this core's mode / cleared by its auto reset: BBB is bought
    bool bbb = false;
    for(auto &x : scen::fills(w->prod_root + "/cores/a/2026-12-11")) bbb = bbb || x.find("BUY 1250@5.0") == 0;
    CHECK(bbb);
  }
}

// A480: a stock of the pre-market list that left the regular list joins it again when it breaks its high of the day,
// with the list's levels moved to that price, until the set time; a restart gives the same row
TEST(a480_a_pre_market_runner_joins_the_regular_list) {
  std::string osa = osa_test::scratch("a480");
  cal::Date day{2026, 12, 23};
  std::string rep = osa + "/screeners/sip/reports/", head = "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Change,Session_Day,Session_Phase\n";
  atomic_write(rep + "sip_daytrade_top10_pre.csv", head + "RUNR,10,10,9,12,13,0.25,2026-12-23,pre\nSLOW,10,10,9,12,13,0.02,2026-12-23,pre\nBOTH,10,10,9,12,13,0.3,2026-12-23,pre\n");
  atomic_write(rep + "sip_daytrade_top10_regular.csv", head + "BOTH,20,20,19,22,23,0.3,2026-12-23,regular\n");
  auto bar = [&](int m, double h, double c) { return Bar{cal::from_et(day, m), px(c), px(h), px(c), px(c), 1000}; };
  std::vector<Bar> bars = {bar(500, 11, 10.8), bar(570, 10.9, 10.7), bar(575, 11.2, 10.9), bar(580, 11.6, 11.5), bar(581, 12, 11.9)};
  J bj = J::array();
  for(const Bar &b : bars)
    bj.push_back(J{{"t", cal::et_iso(b.t)}, {"o", dollars(b.o)}, {"h", dollars(b.h)}, {"l", dollars(b.l)}, {"c", dollars(b.c)}, {"v", 1000}});
  for(const char *s : {"RUNR", "SLOW", "BOTH"}) atomic_write(osa + "/var/osa_sip/cache/bars1m/2026-12-23/" + s + ".json", bj.dump());

  PlanRow pre, r;
  pre.symbol = "RUNR";
  pre.buy = px(10), pre.stop = px(9), pre.t1 = px(12);
  pre.change = 0.25;
  Ts at = cal::from_et(day, 581);
  CHECK(!carried_row(pre, bars, at - 60, 630, r));   // the breaking minute has not closed yet
  CHECK(carried_row(pre, bars, at, 630, r));
  CHECK_EQ(r.buy, px(11.5));
  CHECK_EQ(r.stop, px(10.35));
  CHECK_EQ(r.t1, px(13.8));
  CHECK_EQ(r.time, at);
  CHECK(!carried_row(pre, bars, at, 575, r));        // broke out after the set time
  pre.change = 0.02;
  CHECK(!carried_row(pre, bars, at, 630, r));

  LiveSource src(osa, "");
  src.long_sessions(osa, true);
  src.carry_pre_list(630);
  auto names = [](const std::vector<PlanRow> &v) {
    std::set<std::string> n;
    for(const PlanRow &x : v) n.insert(x.symbol);
    return n;
  };
  std::vector<PlanRow> list;
  src.new_rows(at - 60, day);
  src.take_list(at + 86400 * 365, list);
  CHECK(names(list) == std::set<std::string>{"BOTH"});
  auto rows = src.new_rows(at, day);
  CHECK(names(rows) == std::set<std::string>{"RUNR"});
  CHECK(src.take_list(at + 86400 * 365, list));
  CHECK(names(list) == (std::set<std::string>{"BOTH", "RUNR"}));
  CHECK(src.new_rows(at + 60, day).empty());                    // once
  CHECK(!src.take_list(at + 86400 * 365, list));
  src.new_rows(cal::from_et(day, 631), day);                    // after the set time the regular list stands alone
  CHECK(src.take_list(at + 86400 * 365, list));
  CHECK(names(list) == std::set<std::string>{"BOTH"});
  LiveSource off(osa, "");
  off.long_sessions(osa, true);
  off.new_rows(at, day);
  CHECK(off.take_list(at + 86400 * 365, list) && names(list) == std::set<std::string>{"BOTH"});
}

TEST_MAIN()

// A214: the feed's quote snapshot of AAA for minute mm (file epoch = its start + 5 s; the quote's own time `age` s
// before that)
static void aaa_quote(World &w, int mm, double bid, double ask, int age = 3) {
  std::string dir = w.osa + "/market/snapshots/sip";
  fs::create_directories(dir);
  Ts t = cal::from_et(scen::day(), mm) + 5;
  char iso[48];
  time_t tt = t - age;
  strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%S.123456789Z", gmtime(&tt));
  J doc{{"_source", "alpaca_sip"}, {"AAA", {{"latestQuote", {{"bp", bid}, {"ap", ask}, {"t", iso}}}}}};
  std::ofstream(dir + "/" + std::to_string(t) + ".json") << doc.dump();
}

static void quote_day(World &w, int from, int to) {
  SipManager m(w.opts());
  for(int mm = from; mm <= to; mm++) {
    if(mm == 4 * 60) aaa_bars(w, 10 * 60 + 59, false);   // AAA's last bar is 10:59 (a thin stock: no trades)
    if(mm == 10 * 60) w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n");
    m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
}

// A214: AAA is held (250 shares after T1, the trailing stop at 10.05) and has no bar after 10:59. The quotes are
// checked instead: 10.50 / 10.52 does nothing; at 11:06 the bid is 10.00, under the stop, and the stop sells at the
// bid (10.00, quote_stop). A restart at 11:10 with the snapshot files gone rebuilds the same journal from the quotes
// kept in inputs.jsonl (never a fresh read).
TEST(manager_quote_stop_for_a_held_symbol_without_bars) {
  World one("mg_quote_one"), two("mg_quote_two");
  for(World *w : {&one, &two})
    for(int mm = 11 * 60; mm <= 12 * 60; mm++) aaa_quote(*w, mm, mm < 11 * 60 + 6 ? 10.50 : 10.00, mm < 11 * 60 + 6 ? 10.52 : 10.02);
  quote_day(one, 4 * 60, 20 * 60 + 5);
  std::vector<std::string> f = scen::fills(one.prod_root + "/cores/a/2026-12-11");
  bool quote_stop = false;
  for(auto &x : f)
    if(x.find("SELL 250@10.0 ") == 0) quote_stop = true;
  CHECK(quote_stop);
  int via = 0;
  for(const J &r : read_jsonl(one.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
    if(r.value("type", "") == "fill" && r.value("exit_via", "") == "quote_stop") {
      via++;
      CHECK_EQ(r["price"].get<Px>(), px(10.00));
      CHECK_EQ(r["t"].get<Ts>(), cal::from_et(scen::day(), 11 * 60 + 6));
      CHECK_EQ(r["quote"]["bid"].get<Px>(), px(10.00));
    }
  CHECK_EQ(via, 1);
  int checks = 0, hit = 0;
  for(const J &r : read_jsonl(one.prod_root + "/cores/a/2026-12-11/decisions.jsonl"))
    if(r.value("type", "") == "quote_check") {
      checks++;
      hit += r.value("result", "") == "quote_stop";
    }
  CHECK_EQ(checks, 7);   // 11:00 .. 11:06
  CHECK_EQ(hit, 1);
  std::string in;
  CHECK(read_text(one.prod_root + "/cores/a/2026-12-11/inputs.jsonl", in));
  CHECK(in.find("\"quotes\":[[\"AAA\"") != std::string::npos);
  J s;
  CHECK(read_json(one.prod_root + "/cores/a/2026-12-11/summary.json", s));
  CHECK_EQ(s.value("quote_fills", 0), 1);
  for(const J &r : read_jsonl(one.prod_root + "/var/alerts.jsonl")) CHECK(r.value("key", "").find("held_no_bars:a") != 0);   // flat by 11:06
  // the restart: the snapshot files are gone, the replay uses the recorded quotes
  quote_day(two, 4 * 60, 11 * 60 + 10);
  fs::rename(two.osa + "/market/snapshots", two.osa + "/market/snapshots_gone");
  quote_day(two, 11 * 60 + 11, 20 * 60 + 5);
  CHECK(!one.journal().empty());
  CHECK(one.journal() == two.journal());
  CHECK(!fs::exists(two.prod_root + "/cores/a/2026-12-11/restarts") ||
        [&] {
          for(auto &e : fs::directory_iterator(two.prod_root + "/cores/a/2026-12-11/restarts"))
            if(e.path().filename().string().rfind("replay_", 0) == 0) return false;   // no diverged replay
          return true;
        }());
}

// A214: a quote that is stale (its own time 10 minutes old), crossed or absent never fills; the held symbol with no
// bar is still alerted (A199 held_no_bars), and the alert says it was checked on quotes
TEST(manager_stale_quote_does_nothing_and_held_no_bars_still_fires) {
  World w("mg_quote_stale");
  for(int mm = 11 * 60; mm <= 11 * 60 + 5; mm++) aaa_quote(w, mm, 10.50, 10.52);
  for(int mm = 11 * 60 + 6; mm <= 11 * 60 + 20; mm++) aaa_quote(w, mm, 10.00, 10.02, 600);   // under the stop, stale
  aaa_quote(w, 11 * 60 + 21, 10.00, 9.90);                                                   // crossed (ask under bid)
  quote_day(w, 4 * 60, 12 * 60);
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/journal.jsonl")) CHECK(!r.contains("exit_via"));
  int checks = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/decisions.jsonl")) checks += r.value("type", "") == "quote_check";
  CHECK_EQ(checks, 6);   // 11:00 .. 11:05, the fresh ones
  int gap = 0;
  std::string text;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "") == "held_no_bars:a:2026-12-11:AAA") {
      gap++;
      text = r.value("text", "");
    }
  CHECK_EQ(gap, 1);
  CHECK(text.find("6 quote(s)") != std::string::npos);
  // the stale-price sweep: the old quote under the stop filled nothing and was said once (not every minute)
  int stale = 0;
  std::string stale_text;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "") == "stale_quote:a:2026-12-11:AAA") {
      stale++;
      stale_text = r.value("text", "");
    }
  CHECK_EQ(stale, 1);
  CHECK(stale_text.find("s old") != std::string::npos && stale_text.find("no exit is filled") != std::string::npos);
  Quote q{"AAA", px(10.0), px(10.02), 1000, 1050};
  std::string why;
  CHECK(SnapshotQuotes::usable(q, 1100, 120, &why));
  CHECK(!SnapshotQuotes::usable(q, 1200, 120, &why));   // the snapshot 150 s old
  CHECK(!SnapshotQuotes::usable(q, 1040, 120, &why));   // seen after the minute's end
  CHECK(!SnapshotQuotes::usable(Quote{"AAA", 0, px(10.02), 1000, 1050}, 1100, 120, &why));
  CHECK(!SnapshotQuotes::usable(Quote{"AAA", px(10.03), px(10.02), 1000, 1050}, 1100, 120, &why));
}

// A214: the liquidity floor on the live path. CCC trades once every 5 minutes ($3,000 a bar): at 10:00 it has 6 bars
// in the last 30 minutes, under the floor (15 bars, $10,000), so its entry is refused (journaled, one decision; the
// answer kept in inputs.jsonl, a restart gives the same journal). AAA and BBB, a bar every minute, are bought as
// before. With liquidity_floor off CCC is bought.
static void ccc_world(World &w, bool floor) {
  J c = J::array();
  for(int m = 9 * 60 + 30; m < 16 * 60; m += 5) {
    Ts t = cal::from_et(scen::day(), m);
    char iso[32];
    time_t tt = t;
    strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
    c.push_back(J{{"t", iso}, {"o", 3.0}, {"h", 3.0}, {"l", 3.0}, {"c", 3.0}, {"v", 1000}});
  }
  std::ofstream(w.osa + "/var/osa_sip/cache/bars1m/2026-12-11/CCC.json") << c.dump();
  J j;
  read_json(w.prod_root + "/cores/a/core.json", j);
  if(!floor) j["settings"]["liquidity_floor"] = false;
  else j["settings"]["liquidity_floor_refuse"] = true;   // A285: the floor only logs by default
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
}
static void ccc_day(World &w, int from, int to) {
  SipManager m(w.opts());
  for(int mm = from; mm <= to; mm++) {
    if(mm == 10 * 60)
      w.plan(std::string(HDR) + "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\nBBB,5.00,,4.80,5.60,5.60,3,60,Bullish\n" +
             "CCC,3.00,,2.85,3.30,3.60,2,50,Bullish\n");
    m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
}
TEST(manager_liquidity_floor_refuses_a_thin_entry) {
  World one("mg_liq_one"), two("mg_liq_two"), off("mg_liq_off");
  ccc_world(one, true);
  ccc_world(two, true);
  ccc_world(off, false);
  ccc_day(one, 4 * 60, 20 * 60 + 5);
  std::vector<std::string> f = scen::fills(one.prod_root + "/cores/a/2026-12-11");
  CHECK(!f.empty() && f[0] == "BUY 500@10.0 b1");
  bool bbb = false;
  for(auto &x : f) {
    if(x.find("BUY 1250@5.0") == 0) bbb = true;
    CHECK(x.find("@3.0") == std::string::npos);   // CCC never bought
  }
  CHECK(bbb);
  int refused = 0;
  for(const J &r : read_jsonl(one.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
    if(r.value("type", "") == "refused" && r.value("symbol", "") == "CCC" && r.value("reason", "").rfind("liquidity_floor: 6 bars", 0) == 0)
      refused++;
  CHECK(refused >= 1);
  int dec = 0;
  for(const J &r : read_jsonl(one.prod_root + "/cores/a/2026-12-11/decisions.jsonl"))
    if(r.value("type", "") == "liquidity_floor" && r.value("symbol", "") == "CCC") dec++;
  CHECK_EQ(dec, 1);
  std::string in;
  CHECK(read_text(one.prod_root + "/cores/a/2026-12-11/inputs.jsonl", in));
  CHECK(in.find("\"type\":\"liquidity\"") != std::string::npos);
  ccc_day(two, 4 * 60, 10 * 60 + 20);
  ccc_day(two, 10 * 60 + 21, 20 * 60 + 5);
  CHECK(one.journal() == two.journal());
  ccc_day(off, 4 * 60, 20 * 60 + 5);
  bool ccc = false;
  for(auto &x : scen::fills(off.prod_root + "/cores/a/2026-12-11"))
    if(x.find("BUY") == 0 && x.find("@3.0") != std::string::npos) ccc = true;
  CHECK(ccc);
}

// A222: a long carried past its day end because the flatten found no bar (A201) is sold at the next session's first
// usable price: its first bar, else (a thin stock with no bar) the bid of its first usable quote. Day 1 (Fri 12/11):
// AAA's last bar is 15:54, so the 15:55 flatten finds none and 250 shares are carried out (alert carried, error).
static void quote_on(World &w, const cal::Date &d, int mm, double bid, double ask) {
  std::string dir = w.osa + "/market/snapshots/sip";
  fs::create_directories(dir);
  Ts t = cal::from_et(d, mm) + 5;
  char iso[48];
  time_t tt = t - 3;
  strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%S.123456789Z", gmtime(&tt));
  J doc{{"_source", "alpaca_sip"}, {"AAA", {{"latestQuote", {{"bp", bid}, {"ap", ask}, {"t", iso}}}}}};
  std::ofstream(dir + "/" + std::to_string(t) + ".json") << doc.dump();
}
static void bars_on(World &w, const cal::Date &d, int from, double p) {
  std::string dir = w.osa + "/var/osa_sip/cache/bars1m/" + cal::iso(d);
  fs::create_directories(dir);
  J a = J::array();
  for(int m = from; m < 16 * 60; m++) {
    time_t tt = cal::from_et(d, m);
    char iso[32];
    strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
    a.push_back(J{{"t", iso}, {"o", p}, {"h", p}, {"l", p}, {"c", p}, {"v", 100}});
  }
  std::ofstream(dir + "/AAA.json") << a.dump();
}
static void cycles(SipManager &m, const cal::Date &d, int from, int to) {
  for(int mm = from; mm <= to; mm++) m.cycle(cal::from_et(d, mm) + 30);
}
static int alerts_with(const World &w, const std::string &key) {
  int n = 0;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "") == key) {
      n++;
      CHECK(r.value("level", "") == "error");
    }
  return n;
}
static std::string day_journal(const World &w, const std::string &core, const char *day) {
  std::string t;
  read_text(w.prod_root + "/cores/" + core + "/" + day + "/journal.jsonl", t);
  return t;
}

// Day 2 (Mon 12/14): AAA has no bar at all; its quote 10.30 / 10.34 from 09:30 sells the 250 at the bid at 09:30
// (exit_via quote_carried, the quote kept in inputs.jsonl). A restart at 10:00 with the snapshot files gone rebuilds
// the same journal from the recorded quote.
TEST(manager_carried_long_without_a_bar_sells_on_the_next_sessions_first_quote) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  World one("mg_carryq_one"), two("mg_carryq_two");
  for(World *w : {&one, &two}) {
    aaa_bars(*w, 15 * 60 + 54, false);
    for(int mm = 9 * 60 + 30; mm <= 10 * 60 + 30; mm++) quote_on(*w, d2, mm, 10.30, 10.34);
  }
  {
    SipManager m(one.opts());
    cycles(m, d1, 4 * 60, 20 * 60 + 5);
    one.plan(HDR);   // no rows on 12/14
    cycles(m, d2, 4 * 60, 20 * 60 + 5);
  }
  J out;
  for(const J &r : read_jsonl(one.prod_root + "/cores/a/2026-12-11/journal.jsonl"))
    if(r.value("type", "") == "carry_out") out = r;
  CHECK_EQ(out.value("qty", 0), 250);
  CHECK(out["plan"] == J({{"exit", "next_bar"}}));   // the first carry: no count
  CHECK_EQ(alerts_with(one, "carried:a:2026-12-11:AAA"), 1);
  std::vector<std::string> f2 = scen::fills(one.prod_root + "/cores/a/2026-12-14");
  CHECK(f2.size() == 1 && f2[0].find("SELL 250@10.3 carried") == 0);
  int via = 0;
  for(const J &r : read_jsonl(one.prod_root + "/cores/a/2026-12-14/journal.jsonl")) {
    if(r.value("type", "") == "fill" && r.value("exit_via", "") == "quote_carried") {
      via++;
      CHECK_EQ(r["t"].get<Ts>(), cal::from_et(d2, 9 * 60 + 30));
      CHECK_EQ(r["quote"]["bid"].get<Px>(), px(10.30));
    }
    CHECK(r.value("type", "") != "carry_out");
  }
  CHECK_EQ(via, 1);
  std::string in;
  CHECK(read_text(one.prod_root + "/cores/a/2026-12-14/inputs.jsonl", in));
  CHECK(in.find("\"quotes\":[[\"AAA\"") != std::string::npos);
  J s2;
  CHECK(read_json(one.prod_root + "/cores/a/2026-12-14/summary.json", s2));
  CHECK_EQ(s2.value("quote_fills", 0), 1);
  CHECK(!s2.contains("carried"));
  CHECK_EQ(alerts_with(one, "carried:a:2026-12-14:AAA") + alerts_with(one, "carried_again:a:2026-12-14:AAA"), 0);
  // the restart on day 2: the replay uses the quote kept in inputs.jsonl
  {
    SipManager m(two.opts());
    cycles(m, d1, 4 * 60, 20 * 60 + 5);
    two.plan(HDR);
    cycles(m, d2, 4 * 60, 10 * 60);
  }
  fs::rename(two.osa + "/market/snapshots", two.osa + "/market/snapshots_gone");
  {
    SipManager m(two.opts());
    cycles(m, d2, 10 * 60 + 1, 20 * 60 + 5);
  }
  CHECK(!day_journal(one, "a", "2026-12-14").empty());
  CHECK(day_journal(one, "a", "2026-12-14") == day_journal(two, "a", "2026-12-14"));
}

// Day 2 has no bar and no quote for AAA: it is carried again (plan "carried": 2, alert carried_again, error); day 3
// (Tue 12/15) sells it at its first bar's open (10.40), and nothing is carried after that.
TEST(manager_carried_again_is_escalated_then_sold_at_the_first_bar) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14}, d3{2026, 12, 15};
  World w("mg_carry_again");
  aaa_bars(w, 15 * 60 + 54, false);
  bars_on(w, d3, 9 * 60 + 30, 10.40);
  {
    SipManager m(w.opts());
    cycles(m, d1, 4 * 60, 20 * 60 + 5);
    w.plan(HDR);
    cycles(m, d2, 4 * 60, 20 * 60 + 5);
    cycles(m, d3, 4 * 60, 20 * 60 + 5);
  }
  CHECK(scen::fills(w.prod_root + "/cores/a/2026-12-14").empty());
  J out;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-14/journal.jsonl"))
    if(r.value("type", "") == "carry_out") out = r;
  CHECK_EQ(out.value("qty", 0), 250);
  CHECK_EQ(out["plan"].value("carried", 0), 2);
  CHECK_EQ(alerts_with(w, "carried:a:2026-12-11:AAA"), 1);
  CHECK_EQ(alerts_with(w, "carried_again:a:2026-12-14:AAA"), 1);
  CHECK_EQ(alerts_with(w, "carried:a:2026-12-14:AAA"), 0);
  std::vector<std::string> f3 = scen::fills(w.prod_root + "/cores/a/2026-12-15");
  CHECK(f3.size() == 1 && f3[0].find("SELL 250@10.4 carried") == 0);
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-15/journal.jsonl")) CHECK(r.value("type", "") != "carry_out");
  // the session's own recovery rebuilds the count from the carry_in record
  CoreConfig cfg;
  std::vector<std::string> errs;
  CHECK(load_core_file(w.prod_root + "/cores/a/core.json", cfg, errs));
  Session rs(cfg, w.prod_root + "/cores/a/2026-12-14", d2);
  CHECK(rs.recover());
  CHECK_EQ(rs.day_state().carried.count("AAA"), size_t(1));
  CHECK_EQ(rs.day_state().carried.at("AAA"), 1);
  Session r3(cfg, w.prod_root + "/cores/a/2026-12-15", d3);
  CHECK(r3.recover());
  CHECK(r3.day_state().carried.empty());   // sold: no longer carried
}

// An AI core gets the same carried sale: core b (ai_trader, virtual, stub backend) whose last session (12/11, its
// model then a rules one) carried AAA out for its next-bar sale. On 12/14 AAA has no bar; the first quote sells it at
// the bid (quote_carried), and the AI core's quote path is used for that sale only.
TEST(manager_ai_core_sells_a_carried_long_on_the_first_quote) {
  cal::Date d2{2026, 12, 14};
  World w("mg_carry_ai");
  fs::remove_all(w.prod_root + "/cores/a");
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", j);
  j["name"] = "b";
  j["osa_core"] = "x";
  j["ai"]["backend"] = "stub";
  j["ai"]["memory"] = false;
  fs::create_directories(w.prod_root + "/cores/b/2026-12-11");
  std::ofstream(w.prod_root + "/cores/b/core.json") << j.dump(2);
  Ts end1 = cal::from_et(cal::Date{2026, 12, 11}, 1200);
  append_jsonl(w.prod_root + "/cores/b/2026-12-11/journal.jsonl",
               J{{"type", "carry_out"}, {"symbol", "AAA"}, {"qty", 100}, {"cost", px(1000.0)}, {"realized", 0}, {"last", px(10.0)},
                 {"from_day", "2026-12-11"}, {"plan", J{{"exit", "next_bar"}}}, {"time", "2026-12-11T20:00:00"}, {"t", end1}});
  append_jsonl(w.prod_root + "/cores/b/2026-12-11/journal.jsonl",
               J{{"type", "snapshot"}, {"cash", px(24000.0)}, {"realized", 0}, {"entries", 1}, {"losses", 0}, {"closed", 0},
                 {"positions", J{{"AAA", J{{"qty", 100}, {"cost", px(1000.0)}}}}}, {"time", "2026-12-11T20:00:00"}});
  std::ofstream(w.prod_root + "/cores/b/2026-12-11/summary.json") << "{}\n";
  for(int mm = 9 * 60 + 30; mm <= 9 * 60 + 40; mm++) quote_on(w, d2, mm, 10.20, 10.24);
  w.plan(HDR);
  {
    SipManager m(w.opts());
    cycles(m, d2, 4 * 60, 20 * 60 + 5);
  }
  std::vector<std::string> f = scen::fills(w.prod_root + "/cores/b/2026-12-14");
  CHECK(f.size() == 1 && f[0].find("SELL 100@10.2 carried") == 0);
  int via = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/b/2026-12-14/journal.jsonl")) {
    via += r.value("type", "") == "fill" && r.value("exit_via", "") == "quote_carried";
    CHECK(r.value("type", "") != "carry_out");
  }
  CHECK_EQ(via, 1);
  int checks = 0;
  for(const J &r : read_jsonl(w.prod_root + "/cores/b/2026-12-14/decisions.jsonl")) checks += r.value("type", "") == "quote_check";
  CHECK_EQ(checks, 1);   // 09:30 only: flat after it
}

// A262: an AI core's position carried overnight keeps its trade record (setup, risk, entry time). Before A262 the
// carry saved the record with an empty day, from_json refused it at the carry in, and the close then recorded the
// trade as unknown with no risk (r_mult 0) and no entry time. Three runs of the D47 two days with the trade memory on:
// (1) as built now, (2) day 1's carry_out rewritten to the pre-A262 form (empty day): read with the day it was carried
// from, (3) a record that cannot be read: the day 2 trade still closes, and the carry is alerted and logged.
namespace {
std::vector<J> a262_trades(const std::string &prod_root) {
  std::vector<J> out;
  for(const auto &e : fs::recursive_directory_iterator(prod_root + "/cores/b"))
    if(e.path().filename() == "trades.jsonl")
      for(const J &r : read_jsonl(e.path().string())) out.push_back(r);
  return out;
}
void a262_rewrite_carry(const std::string &journal, const std::function<void(J &)> &f) {
  std::vector<J> recs = read_jsonl(journal);
  std::ofstream o(journal, std::ios::trunc);
  for(J &r : recs) {
    if(r.value("type", "") == "carry_out") f(r);
    o << r.dump() << "\n";
  }
}
}  // namespace

TEST(a262_a_carried_ai_trade_keeps_its_record) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  for(int mode = 0; mode < 3; mode++) {
    AiCarry c("mg_a262_" + std::to_string(mode));
    {
      J j;
      read_json(c.w.prod_root + "/cores/b/core.json", j);
      j["ai"]["memory"] = true;
      std::ofstream(c.w.prod_root + "/cores/b/core.json") << j.dump(2);
    }
    {
      SipManager m(c.w.opts());
      c.run(m, d1, 4 * 60, 20 * 60 + 5);
    }
    std::string j1 = c.w.prod_root + "/cores/b/2026-12-11/journal.jsonl";
    J rec1;
    for(const J &r : read_jsonl(j1))
      if(r.value("type", "") == "carry_out") rec1 = r["plan"]["memory"]["record"];
    CHECK(rec1.is_object());
    CHECK_EQ(rec1.value("day", ""), std::string("2026-12-11"));   // the carry saves a record that reads back
    if(mode == 1) a262_rewrite_carry(j1, [](J &r) { r["plan"]["memory"]["record"]["day"] = ""; });
    if(mode == 2) a262_rewrite_carry(j1, [](J &r) { r["plan"]["memory"]["record"] = "not a record"; });
    {
      SipManager m(c.w.opts());
      c.run(m, d2, 4 * 60, 20 * 60 + 5);
    }
    std::vector<std::string> f2 = scen::fills(c.w.prod_root + "/cores/b/2026-12-14");
    CHECK(f2.size() == 1 && f2[0].find("SELL 100@12.1 t1") == 0);   // the position is managed either way
    std::vector<J> tr = a262_trades(c.w.prod_root);
    CHECK_EQ(tr.size(), size_t(1));
    if(tr.empty()) continue;
    const J &t = tr[0];
    CHECK_EQ(t.value("symbol", ""), std::string("AAA"));
    CHECK_EQ(t.value("pnl", 0.0), 210.0);
    int alerts = 0;
    for(const J &r : read_jsonl(c.w.prod_root + "/var/alerts.jsonl")) alerts += r.value("key", "").rfind("carry_record:b:AAA", 0) == 0;
    int errors = 0;
    for(const J &r : read_jsonl(c.w.prod_root + "/cores/b/2026-12-14/decisions.jsonl"))
      errors += r.value("result", "") == "error" && r.value("why", "").find("carried trade record") != std::string::npos;
    if(mode < 2) {   // the record came through: the entry time, the setup and the risk (1.00 a share, 100 bought)
      CHECK_EQ(t.value("entered", Ts(0)), rec1.value("entered", Ts(-1)));
      CHECK(t.value("entered", Ts(0)) > 0);
      CHECK_EQ(t.value("setup", ""), rec1.value("setup", std::string("x")));
      CHECK_EQ(t.value("r_mult", 0.0), 2.1);
      CHECK(t.value("hold_min", 0) > 0);
      CHECK_EQ(alerts, 0);
      CHECK_EQ(errors, 0);
    } else {   // never silent: alerted once and logged in the day's decisions
      CHECK_EQ(t.value("entered", Ts(-1)), Ts(0));
      CHECK_EQ(alerts, 1);
      CHECK_EQ(errors, 1);
    }
  }
  // the unit: a pre-A262 record (empty day) reads with the day it was carried from; junk does not, with a reason
  TradeRecord r;
  std::string why;
  J old{{"core", "b"}, {"day", ""}, {"symbol", "ASTS"}, {"closed", 0}, {"setup", "pullback_support_limit"}, {"entered", 1797950400}};
  CHECK(!TradeRecord::from_json(old, r));
  CHECK(carried_record(old, "2026-12-22", r, &why));
  CHECK_EQ(r.day, std::string("2026-12-22"));
  CHECK_EQ(r.setup, std::string("pullback_support_limit"));
  CHECK_EQ(r.entered, Ts(1797950400));
  CHECK(!carried_record(J("junk"), "2026-12-22", r, &why));
  CHECK(!why.empty());
  J nosym{{"core", "b"}, {"day", ""}, {"closed", 0}};
  CHECK(!carried_record(nosym, "2026-12-22", r, &why));
}

// The broker's borrow facts through the manager (session.h BorrowFacts): a live core that may sell short starts its day
// at 04:00:01 with no asset list of that day (the list is refreshed at 04:02): an unknown reading is kept from 04:01;
// the next cycle after the refresh keeps that day's list from the next minute it trades, and no reading after it. A
// restart writes nothing new. A day whose list never comes is warned once, after borrow_list_warn_after (04:30); its
// shorts are not refused for it (an unknown reading passes: AGENTS.md rule 11)
static void borrow_core(World &w) {
  J j;
  read_json(w.prod_root + "/cores/a/core.json", j);
  j["settings"]["allow_short"] = true;
  j["settings"]["shortable_check_since"] = "2026-12-11 00:00";
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
}
static std::vector<J> borrow_records(World &w) {
  std::vector<J> v;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/2026-12-11/inputs.jsonl"))
    if(r.value("type", "") == "borrow") v.push_back(r);
  return v;
}

TEST(borrow_list_read_until_the_days_list_is_seen) {
  World w("mg_borrow");
  borrow_core(w);
  ManagerOptions o = w.opts();
  {
    SipManager m(o);
    m.cycle(cal::from_et(scen::day(), 4 * 60) + 1);   // 04:00:01: no list yet
  }
  std::vector<J> b = borrow_records(w);
  CHECK_EQ(b.size(), size_t(1));
  if(b.size() == 1) {
    CHECK(!b[0].value("known", true));
    CHECK_EQ(b[0].value("at", Ts(0)), cal::from_et(scen::day(), 4 * 60 + 1));   // the 04:00 minute's orders on
  }
  {
    SipManager m(o);   // a restart at 04:01:30 (before the refresh): the unknown reading stands, nothing new
    m.cycle(cal::from_et(scen::day(), 4 * 60 + 1) + 30);
    CHECK_EQ(borrow_records(w).size(), size_t(1));
    std::string assets = w.osa + "/var/osa_sip/cache/alpaca_assets.json";   // refreshed at 04:02:03
    std::ofstream(assets) << J::array({J{{"symbol", "SHRT"}, {"shortable", false}, {"easy_to_borrow", false}},
                                       J{{"symbol", "OKAY"}, {"shortable", true}, {"easy_to_borrow", true}}}).dump();
    Ts refreshed = cal::from_et(scen::day(), 4 * 60 + 2) + 3;
    struct utimbuf u{static_cast<time_t>(refreshed), static_cast<time_t>(refreshed)};
    CHECK_EQ(utime(assets.c_str(), &u), 0);
    m.cycle(cal::from_et(scen::day(), 4 * 60 + 3) + 20);   // 04:03:20: the day's list
  }
  b = borrow_records(w);
  CHECK_EQ(b.size(), size_t(2));
  if(b.size() == 2) {
    CHECK(b[1].value("known", false));
    CHECK(b[1]["not_shortable"] == J::array({"SHRT"}));
    CHECK_EQ(b[1].value("asof", ""), std::string("2026-12-11T04:02:03"));
    // the next minute to trade at 04:03:20 is still 04:00 (a minute is traded 75 s after it ends): its orders, dated
    // 04:01, are the first the list applies to, here and in a restart's replay
    CHECK_EQ(b[1].value("at", Ts(0)), cal::from_et(scen::day(), 4 * 60 + 1));
  }
  {
    SipManager m(o);   // a restart at 04:05: the readings are the day's record, none added
    m.cycle(cal::from_et(scen::day(), 4 * 60 + 5));
  }
  CHECK_EQ(borrow_records(w).size(), size_t(2));
  int warned = 0;
  for(const J &r : read_jsonl(w.prod_root + "/var/alerts.jsonl")) warned += r.value("key", "").rfind("borrow_list:", 0) == 0;
  CHECK_EQ(warned, 0);   // the list came before 04:30

  World n("mg_borrow_never");
  borrow_core(n);
  {
    SipManager m(n.opts());
    for(int mm : {4 * 60, 4 * 60 + 29, 4 * 60 + 31, 4 * 60 + 40}) m.cycle(cal::from_et(scen::day(), mm) + 1);
  }
  int all = 0;
  for(const J &r : read_jsonl(n.prod_root + "/var/alerts.jsonl"))
    if(r.value("key", "") == "borrow_list:2026-12-11") all++;
  CHECK_EQ(all, 1);
  CHECK_EQ(borrow_records(n).size(), size_t(1));   // one unknown reading, not one a cycle

  // today's list where every stock is shortable: known (status "shortable"), not "unknown", and no warning
  World c("mg_borrow_clean");
  borrow_core(c);
  {
    std::string assets = c.osa + "/var/osa_sip/cache/alpaca_assets.json";
    fs::create_directories(fs::path(assets).parent_path());
    std::ofstream(assets) << J::array({J{{"symbol", "OKAY"}, {"shortable", true}, {"easy_to_borrow", true}}}).dump();
    Ts refreshed = cal::from_et(scen::day(), 4 * 60 + 2) + 3;
    struct utimbuf u{static_cast<time_t>(refreshed), static_cast<time_t>(refreshed)};
    CHECK_EQ(utime(assets.c_str(), &u), 0);
    SipManager m(c.opts());
    for(int mm : {4 * 60 + 3, 4 * 60 + 31, 4 * 60 + 40}) m.cycle(cal::from_et(scen::day(), mm) + 1);
  }
  std::vector<J> cb = borrow_records(c);
  CHECK_EQ(cb.size(), size_t(1));
  if(cb.size() == 1) {
    CHECK(cb[0].value("known", false));
    CHECK(cb[0]["not_shortable"] == J::array());
  }
  BorrowFacts bf;
  BorrowList bl;
  bl.known = true;
  bf.lists.push_back(bl);
  CHECK_EQ(bf.status("OKAY", 0), std::string("shortable"));
  int clean_warned = 0;
  for(const J &r : read_jsonl(c.prod_root + "/var/alerts.jsonl")) clean_warned += r.value("key", "").rfind("borrow_list:", 0) == 0;
  CHECK_EQ(clean_warned, 0);
}

// Owner 12/25: a short the day-end flatten could not cover is carried and covered at the next session's first real
// price, as a long is (A201, A222). Before, a stock whose bars stopped at 13:00 was booked as covered at 20:00 at its
// last price, seven hours old. Here on 12/11: sold short at 4.38 (stop 5.32: 250 / 0.94 = 265 shares) at 12:30, the
// last bar at 13:00 closes at 4.505.
static void sym_bars(World &w, const cal::Date &d, const std::string &sym, const std::vector<std::tuple<int, int, double>> &runs) {
  std::string dir = w.osa + "/var/osa_sip/cache/bars1m/" + cal::iso(d);
  fs::create_directories(dir);
  J a = J::array();
  for(const auto &r : runs)
    for(int m = std::get<0>(r); m <= std::get<1>(r); m++) {
      double p = std::get<2>(r);
      time_t tt = cal::from_et(d, m);
      char iso[32];
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      a.push_back(J{{"t", iso}, {"o", p}, {"h", p}, {"l", p}, {"c", p}, {"v", 100}});
    }
  std::ofstream(dir + "/" + sym + ".json") << a.dump();
}
static void sym_quote(World &w, const cal::Date &d, int mm, const std::string &sym, double bid, double ask) {
  std::string dir = w.osa + "/market/snapshots/sip";
  fs::create_directories(dir);
  Ts t = cal::from_et(d, mm) + 5;
  char iso[48];
  time_t tt = t - 3;
  strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%S.123456789Z", gmtime(&tt));
  J doc{{"_source", "alpaca_sip"}, {sym, {{"latestQuote", {{"bp", bid}, {"ap", ask}, {"t", iso}}}}}};
  std::ofstream(dir + "/" + std::to_string(t) + ".json") << doc.dump();
}
static const char *SHORT_HDR = "Side,Ticker,Short_Score,Short_Entry,Stop_Cover,Cover_Target_1,Direction\n";
static void short_plan(World &w, const std::string &rows) {
  std::ofstream(w.osa + "/cores/x/screeners/sip/reports/sip_daytrade_short_top10.csv") << SHORT_HDR << rows;
}
static void leftover_short_world(World &w) {
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/short_bias/core.json", j);
  j["name"] = "a";
  j["osa_core"] = "x";
  std::ofstream(w.prod_root + "/cores/a/core.json") << j.dump(2);
  short_plan(w, "short,QZSH,60,4.38,5.32,3.86,Bearish\n");
  sym_bars(w, scen::day(), "QZSH", {{9 * 60 + 30, 12 * 60 + 29, 4.30}, {12 * 60 + 30, 12 * 60 + 59, 4.38}, {13 * 60, 13 * 60, 4.505}});
}
static J last_row(const World &w, const char *day, const std::string &type) {
  J out;
  for(const J &r : read_jsonl(w.prod_root + "/cores/a/" + day + "/journal.jsonl"))
    if(r.value("type", "") == type) out = r;
  return out;
}

// 12/11 books nothing at 20:00: the short is carried out with its cost (265 x 4.38 = 1,160.70) and the cash held
// against it. 12/14's first bar opens at 4.70: covered there, P&L 265 x (4.38 - 4.70) = -84.80, and the cash is
// 25,000 - 84.80, as if the short had been sold and covered in one day.
TEST(manager_leftover_short_is_carried_and_covered_at_the_next_real_price) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  World w("mg_shcarry");
  leftover_short_world(w);
  sym_bars(w, d2, "QZSH", {{9 * 60 + 40, 15 * 60 + 59, 4.70}});
  {
    SipManager m(w.opts());
    cycles(m, d1, 4 * 60, 20 * 60 + 5);
    short_plan(w, "");
    cycles(m, d2, 4 * 60, 20 * 60 + 5);
  }
  std::vector<std::string> f1 = scen::fills(w.prod_root + "/cores/a/2026-12-11");
  CHECK_EQ(f1.size(), size_t(1));   // the sale only: no made-up cover at 20:00
  CHECK(!f1.empty() && f1[0].find("SHORT 265@4.38 s1") == 0);
  J out = last_row(w, "2026-12-11", "carry_out"), snap = last_row(w, "2026-12-11", "snapshot");
  CHECK_EQ(out.value("symbol", ""), std::string("QZSH"));
  CHECK_EQ(out.value("side", ""), std::string("short"));
  CHECK_EQ(out.value("qty", 0), 265);
  CHECK_EQ(out.value("cost", Money(0)), px(4.38) * 265);
  CHECK(out.value("held", Money(0)) > px(4.38) * 265);
  CHECK_EQ(out.value("last", Px(0)), px(4.505));
  CHECK(out["plan"] == J({{"exit", "next_bar"}}));
  CHECK_EQ(snap.value("realized", Money(-1)), Money(0));
  CHECK_EQ(snap["shorts"]["QZSH"].value("qty", 0), 265);
  CHECK_EQ(alerts_with(w, "carried:a:2026-12-11:QZSH"), 1);
  J s1, s2;
  CHECK(read_json(w.prod_root + "/cores/a/2026-12-11/summary.json", s1));
  CHECK(s1.contains("carried") && s1["carried"].size() == 1 && s1["carried"][0].value("side", "") == "short");
  // the next session: it starts with the short and the same cash, and covers at the first bar's open
  J in = last_row(w, "2026-12-14", "carry_in"), fill = last_row(w, "2026-12-14", "fill"), end = last_row(w, "2026-12-14", "snapshot");
  CHECK_EQ(in.value("side", ""), std::string("short"));
  std::vector<std::string> f2 = scen::fills(w.prod_root + "/cores/a/2026-12-14");
  CHECK_EQ(f2.size(), size_t(1));
  CHECK(!f2.empty() && f2[0].find("COVER 265@4.7 carried") == 0);
  CHECK_EQ(fill.value("t", Ts(0)), cal::from_et(d2, 9 * 60 + 40));
  CHECK_EQ(end.value("realized", Money(0)), -px(0.32) * 265);
  CHECK_EQ(end.value("cash", Money(0)), px(25000.0) - px(0.32) * 265);
  CHECK(!end["shorts"].contains("QZSH"));
  CHECK(last_row(w, "2026-12-14", "carry_out").is_null());
  CHECK_EQ(alerts_with(w, "carried:a:2026-12-14:QZSH") + alerts_with(w, "carried_again:a:2026-12-14:QZSH"), 0);
  CHECK(read_json(w.prod_root + "/cores/a/2026-12-14/summary.json", s2));
  CHECK(!s2.contains("carried"));
}

// 12/14 has no bar of QZSH: the first quote, 4.60 / 4.66 at 09:30, covers it at the ask (quote_carried). A restart at
// 10:00 with the snapshot files gone gives the same journal from the quote kept in inputs.jsonl.
TEST(manager_carried_short_without_a_bar_covers_at_the_first_quotes_ask) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  World one("mg_shcarryq_one"), two("mg_shcarryq_two");
  for(World *w : {&one, &two}) {
    leftover_short_world(*w);
    for(int mm = 9 * 60 + 30; mm <= 10 * 60 + 30; mm++) sym_quote(*w, d2, mm, "QZSH", 4.60, 4.66);
  }
  {
    SipManager m(one.opts());
    cycles(m, d1, 4 * 60, 20 * 60 + 5);
    short_plan(one, "");
    cycles(m, d2, 4 * 60, 20 * 60 + 5);
  }
  std::vector<std::string> f2 = scen::fills(one.prod_root + "/cores/a/2026-12-14");
  CHECK_EQ(f2.size(), size_t(1));
  CHECK(!f2.empty() && f2[0].find("COVER 265@4.66 carried") == 0);
  J fill = last_row(one, "2026-12-14", "fill");
  CHECK_EQ(fill.value("exit_via", ""), std::string("quote_carried"));
  CHECK_EQ(fill.value("t", Ts(0)), cal::from_et(d2, 9 * 60 + 30));
  CHECK(fill.value("why", "").find("a short carried") == 0);
  {
    SipManager m(two.opts());
    cycles(m, d1, 4 * 60, 20 * 60 + 5);
    short_plan(two, "");
    cycles(m, d2, 4 * 60, 10 * 60);
  }
  fs::rename(two.osa + "/market/snapshots", two.osa + "/market/snapshots_gone");
  {
    SipManager m(two.opts());
    cycles(m, d2, 10 * 60 + 1, 20 * 60 + 5);
  }
  CHECK(!day_journal(one, "a", "2026-12-14").empty());
  CHECK(day_journal(one, "a", "2026-12-14") == day_journal(two, "a", "2026-12-14"));
}

// No bar and no quote on 12/14: carried again (day 2, alerted carried_again), covered at 12/15's first bar. The
// session's own recovery gives the same short book, cash and count from the carry_in record.
TEST(manager_carried_short_again_is_escalated_then_covered) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14}, d3{2026, 12, 15};
  World w("mg_shcarry_again");
  leftover_short_world(w);
  sym_bars(w, d3, "QZSH", {{9 * 60 + 30, 15 * 60 + 59, 4.20}});
  {
    SipManager m(w.opts());
    cycles(m, d1, 4 * 60, 20 * 60 + 5);
    short_plan(w, "");
    cycles(m, d2, 4 * 60, 20 * 60 + 5);
    cycles(m, d3, 4 * 60, 20 * 60 + 5);
  }
  CHECK(scen::fills(w.prod_root + "/cores/a/2026-12-14").empty());
  J out1 = last_row(w, "2026-12-11", "carry_out"), out2 = last_row(w, "2026-12-14", "carry_out");
  CHECK_EQ(out2["plan"].value("carried", 0), 2);
  for(const char *k : {"qty", "cost", "held", "realized"}) CHECK(out1[k] == out2[k]);   // nothing lost on the way
  CHECK_EQ(alerts_with(w, "carried:a:2026-12-11:QZSH"), 1);
  CHECK_EQ(alerts_with(w, "carried_again:a:2026-12-14:QZSH"), 1);
  std::vector<std::string> f3 = scen::fills(w.prod_root + "/cores/a/2026-12-15");
  CHECK_EQ(f3.size(), size_t(1));
  CHECK(!f3.empty() && f3[0].find("COVER 265@4.2 carried") == 0);
  CHECK_EQ(last_row(w, "2026-12-15", "snapshot").value("realized", Money(0)), px(0.18) * 265);
  CoreConfig cfg;
  std::vector<std::string> errs;
  CHECK(load_core_file(w.prod_root + "/cores/a/core.json", cfg, errs));
  Session r2(cfg, w.prod_root + "/cores/a/2026-12-14", d2);
  CHECK(r2.recover());
  CHECK_EQ(r2.held_short("QZSH"), Qty(265));
  CHECK_EQ(r2.held("QZSH"), Qty(0));
  CHECK(r2.day_state().carried.empty());
  CHECK_EQ(r2.day_state().carried_short.at("QZSH"), 1);
  CHECK_EQ(r2.day_state().cash, last_row(w, "2026-12-14", "snapshot").value("cash", Money(0)));
  Session r3(cfg, w.prod_root + "/cores/a/2026-12-15", d3);
  CHECK(r3.recover());
  CHECK_EQ(r3.held_short("QZSH"), Qty(0));
  CHECK(r3.day_state().carried_short.empty());
}

// A restart whose journal is pinned (its replay differs: a row the replay does not write) keeps the carried short's
// waiting cover: no executor takes the short over, and the first bar still covers it.
TEST(manager_pinned_restart_keeps_a_carried_shorts_cover) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  World w("mg_shcarry_pin");
  leftover_short_world(w);
  sym_bars(w, d2, "QZSH", {{11 * 60, 15 * 60 + 59, 4.70}});
  {
    SipManager m(w.opts());
    cycles(m, d1, 4 * 60, 20 * 60 + 5);
    short_plan(w, "");
    cycles(m, d2, 4 * 60, 10 * 60);
  }
  {
    std::ofstream j(w.prod_root + "/cores/a/2026-12-14/journal.jsonl", std::ios::app);
    j << J{{"type", "test_marker"}, {"time", "2026-12-14T10:00:00"}}.dump() << "\n";
  }
  {
    SipManager m(w.opts());
    cycles(m, d2, 10 * 60 + 1, 20 * 60 + 5);
  }
  CHECK(!last_row(w, "2026-12-14", "replay_pinned").is_null());
  std::vector<std::string> f2 = scen::fills(w.prod_root + "/cores/a/2026-12-14");
  CHECK_EQ(f2.size(), size_t(1));
  CHECK(!f2.empty() && f2[0].find("COVER 265@4.7 carried") == 0);
  CHECK_EQ(last_row(w, "2026-12-14", "fill").value("t", Ts(0)), cal::from_et(d2, 11 * 60));
}

// An AI core's short still held at 20:00 (virtual) is carried the same way: no cover at the last price, no alert (it is
// never flattened), and covered at the next session's first bar. AAA sold short at 10.00 (stop 11.60, 100 shares), day 2
// opens at 10.50: -50.00. Its trade record keeps its side, entry time and risk (R = -0.50 / 1.60).
TEST(manager_ai_short_is_carried_and_keeps_its_record) {
  cal::Date d1{2026, 12, 11}, d2{2026, 12, 14};
  AiCarry c("mg_ai_short_carry");
  {
    J j;
    read_json(c.w.prod_root + "/cores/b/core.json", j);
    j["ai"]["memory"] = true;
    j["settings"]["allow_short"] = true;
    std::ofstream(c.w.prod_root + "/cores/b/core.json") << j.dump(2);
    J plan{{"schema", "trade_plan/1"},
           {"day", "2026-12-11"},
           {"entries", J::array({J{{"ticker", "AAA"}, {"side", "short"}, {"buy", 10.00}, {"stop", 11.60}, {"target", 8.00}, {"shares", 100}}})}};
    std::ofstream(c.w.prod_root + "/cores/b/2026-12-11/inputs.jsonl")
        << J{{"type", "ai"}, {"t", cal::from_et(scen::day(), 241)}, {"ok", true}, {"fresh", true}, {"decision", plan}, {"cost_usd", 0.0}, {"error", ""}}.dump() << "\n";
  }
  {
    SipManager m(c.w.opts());
    c.run(m, d1, 4 * 60, 20 * 60 + 5);
    c.run(m, d2, 4 * 60, 20 * 60 + 5);
  }
  std::vector<std::string> f1 = scen::fills(c.w.prod_root + "/cores/b/2026-12-11"), f2 = scen::fills(c.w.prod_root + "/cores/b/2026-12-14");
  CHECK_EQ(f1.size(), size_t(1));
  CHECK(!f1.empty() && f1[0].find("SHORT 100@10.0") == 0);
  CHECK_EQ(f2.size(), size_t(1));
  CHECK(!f2.empty() && f2[0].find("COVER 100@10.5 carried") == 0);
  CHECK_EQ(alerts_with(c.w, "carried:b:2026-12-11:AAA"), 0);
  std::vector<J> tr = a262_trades(c.w.prod_root);
  CHECK_EQ(tr.size(), size_t(1));
  if(tr.empty()) return;
  CHECK_EQ(tr[0].value("side", ""), std::string("short"));
  CHECK_EQ(tr[0].value("pnl", 0.0), -50.0);
  CHECK(tr[0].value("entered", Ts(0)) > 0);
  CHECK(std::fabs(tr[0].value("r_mult", 0.0) + 0.3125) < 0.005);
}
