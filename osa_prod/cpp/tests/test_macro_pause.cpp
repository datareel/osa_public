// SPDX-License-Identifier: GPL-3.0-or-later
// The macro calendar and the pause on major events (CHANGELOG D35, docs/core_settings.md "Pause on major events"):
// one calendar file loaded strictly (unknown keys refused); a core with pause_on_major_event takes no new entry from
// pause_window_min (default 15) minutes before to as many after a major event, only when the setting is on; exits still run; a change of
// the setting applies on the next cycle (no restart).
#include "macro_calendar.h"
#include "scenario.h"
#include "test_main.h"

using namespace osa;

static bool has(const std::vector<std::string> &errs, const std::string &w) {
  for(const auto &e : errs)
    if(e.find(w) != std::string::npos) return true;
  return false;
}

// FOMC at 14:00 on the scenario day (2026-12-11), a minor release at 08:30
static std::vector<MacroEvent> day_events() {
  std::vector<MacroEvent> all;
  std::vector<std::string> e;
  CHECK(load_macro_calendar(J::parse(R"({"schema": "macro_calendar/1", "events": [
      {"date": "2026-12-11", "time": "14:00", "name": "FOMC decision", "major": true},
      {"date": "2026-12-11", "time": "08:30", "name": "PPI", "major": false},
      {"date": "2026-12-12", "time": "10:00", "name": "Other day", "major": true}]})"),
                            all, e));
  return major_events_on(all, scen::day());
}

TEST(calendar_loads_strictly) {
  std::vector<MacroEvent> v;
  std::vector<std::string> e;
  CHECK(load_macro_calendar(J::parse(R"({"schema": "macro_calendar/1", "events": [
      {"date": "2026-12-16", "time": "14:00", "name": "FOMC decision", "major": true}]})"), v, e));
  CHECK_EQ(v.size(), size_t(1));
  CHECK_EQ(v[0].at, cal::from_et(cal::Date{2026, 12, 16}, 14 * 60));
  struct Bad {
    const char *doc, *why;
  };
  for(const Bad &b : {Bad{R"({"schema": "macro_calendar/1", "events": [], "types": {}})", "types: unknown key"},
                      Bad{R"({"schema": "macro_calendar/2", "events": []})", "schema: must be"},
                      Bad{R"({"schema": "macro_calendar/1"})", "events: must be a list"},
                      Bad{R"({"schema": "macro_calendar/1", "events": [{"date": "2026-12-16", "time": "14:00", "name": "X", "major": true, "group": "FOMC"}]})", "events[0].group: unknown key"},
                      Bad{R"({"schema": "macro_calendar/1", "events": [{"date": "2026-12-16", "time": "2pm", "name": "X", "major": true}]})", "events[0].time"},
                      Bad{R"({"schema": "macro_calendar/1", "events": [{"date": "2026-13-16", "time": "14:00", "name": "X", "major": true}]})", "events[0].date"},
                      Bad{R"({"schema": "macro_calendar/1", "events": [{"date": "2026-12-16", "time": "14:00", "name": "X", "major": "yes"}]})", "events[0].major"},
                      Bad{R"({"schema": "macro_calendar/1", "events": [{"date": "2026-12-16", "time": "14:00", "major": true}]})", "events[0].name"}}) {
    std::vector<MacroEvent> out{MacroEvent{}};
    std::vector<std::string> errs;
    CHECK(!load_macro_calendar(J::parse(b.doc), out, errs));
    CHECK(out.empty());   // refused whole: no event is used
    CHECK(has(errs, b.why));
    if(!has(errs, b.why)) std::cout << "  want '" << b.why << "' in " << J(errs).dump() << "\n";
  }
  // the repo's reviewed calendar is valid and has major events
  std::vector<MacroEvent> repo;
  std::vector<std::string> re;
  CHECK(load_macro_calendar_file(std::string(OSA_BUILD_REPO) + "/etc/macro_calendar.json", repo, re));
  int major = 0;
  for(const MacroEvent &m : repo) major += m.major ? 1 : 0;
  CHECK(major > 0);
  // the data root's own copy wins over the repo's
  std::string prod_root = osa_test::scratch("macro_path");
  CHECK_EQ(macro_calendar_path(prod_root, OSA_BUILD_REPO), std::string(OSA_BUILD_REPO) + "/etc/macro_calendar.json");
  CHECK(atomic_write(prod_root + "/etc/macro_calendar.json", "{}"));
  CHECK_EQ(macro_calendar_path(prod_root, OSA_BUILD_REPO), prod_root + "/etc/macro_calendar.json");
}

static CoreConfig om(bool pause, int window = 15) {
  CoreConfig c = scen::core("open_momentum");
  c.trade.pause_window_min = window;
  c.trade.entry_end = 15 * 60 + 30;   // the event is at 14:00: entries allowed until 15:30
  c.trade.pause_on_major_event = pause;
  return c;
}

static OrderIntent buy(const std::string &sym) {
  OrderIntent o;
  o.symbol = sym;
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.qty = 100;
  o.limit = px(10.00);
  o.risk_stop = px(9.50);
  o.purpose = Purpose::Entry;
  o.tag = "b1";
  return o;
}

static std::string entry_at(bool pause, int hh, int mm, int window = 15) {
  Session s(om(pause, window), "", scen::day());
  s.set_macro_events(day_events());
  SubmitResult r = s.submit(buy("AAA"), scen::at(hh, mm));
  return r.ok ? "" : r.reason;
}

TEST(entry_refused_inside_the_window_only_when_on) {
  CHECK_EQ(day_events().size(), size_t(1));   // the minor release and the other day's event are not paused on
  CHECK_EQ(entry_at(true, 13, 44), std::string());
  CHECK(entry_at(true, 13, 45).rfind("macro_pause: FOMC decision at 14:00 ET", 0) == 0);
  CHECK(entry_at(true, 14, 0).rfind("macro_pause:", 0) == 0);
  CHECK(entry_at(true, 14, 14).rfind("macro_pause:", 0) == 0);
  CHECK_EQ(entry_at(true, 14, 15), std::string());
  CHECK_EQ(entry_at(true, 8, 30).find("macro_pause"), std::string::npos);   // not major
  // off (the default): the same entries go ahead
  CHECK_EQ(entry_at(false, 13, 45), std::string());
  CHECK_EQ(entry_at(false, 14, 0), std::string());
  // the window is the core's pause_window_min: 30 -> 13:30 to 14:29; 1 -> 13:59 to 14:00
  CHECK_EQ(entry_at(true, 13, 29, 30), std::string());
  CHECK(entry_at(true, 13, 30, 30).rfind("macro_pause: FOMC decision at 14:00 ET (no new entry 30 min", 0) == 0);
  CHECK(entry_at(true, 14, 29, 30).rfind("macro_pause:", 0) == 0);
  CHECK_EQ(entry_at(true, 14, 30, 30), std::string());
  CHECK_EQ(entry_at(true, 13, 58, 1), std::string());
  CHECK(entry_at(true, 13, 59, 1).rfind("macro_pause:", 0) == 0);
  CHECK_EQ(entry_at(true, 14, 1, 1), std::string());
  // no calendar (none loaded, or a refused one): nothing is paused
  Session s(om(true), "", scen::day());
  CHECK(s.submit(buy("AAA"), scen::at(14, 0)).ok);
}

TEST(exits_run_inside_the_window) {
  Session s(om(true), "", scen::day());
  s.set_macro_events(day_events());
  CHECK(s.submit(buy("AAA"), scen::at(13, 30)).ok);
  s.on_bar("AAA", Bar{scen::at(13, 31), px(10), px(10), px(10), px(10), 1000});
  CHECK_EQ(s.held("AAA"), Qty(100));
  OrderIntent sell;
  sell.symbol = "AAA";
  sell.side = Side::Sell;
  sell.type = OrderType::Limit;
  sell.qty = 100;
  sell.limit = px(10.50);
  sell.purpose = Purpose::Target;
  sell.tag = "t1";
  SubmitResult r = s.submit(sell, scen::at(14, 0));
  CHECK(r.ok);
  OrderIntent stop = sell;
  stop.type = OrderType::Stop;
  stop.limit = 0;
  stop.stop = px(9.50);
  stop.purpose = Purpose::Stop;
  stop.tag = "sl";
  CHECK(s.submit(stop, scen::at(14, 1)).ok);
  // the flatten inside the window still sells
  s.flatten(scen::at(14, 5), "test");
  s.on_bar("AAA", Bar{scen::at(14, 6), px(10), px(10), px(10), px(10), 1000});
  CHECK_EQ(s.held("AAA"), Qty(0));
}

// A ConfigFeed that hands over a changed config at one minute (as the host does on a core.json edit)
struct FlipAt : ConfigFeed {
  Ts at = 0;
  CoreConfig next;
  bool poll(Ts now, CoreConfig &cfg, J &changes) override {
    if(now != at) return false;
    cfg = next;
    changes = J::array({J{{"key", "settings.pause_on_major_event"}, {"old", false}, {"new", true}}});
    return true;
  }
};

static std::vector<std::pair<std::string, std::string>> buys_with_time(CoreConfig cfg, ConfigFeed *feed, const std::string &out) {
  scen::Source src;
  src.row(13, 30, 0, "AAA", 10.00, 9.50, 11.00, 12.00);
  src.row(14, 0, 0, "BBB", 10.00, 9.50, 11.00, 12.00);
  src.flat("AAA", 13 * 60 + 30, 15 * 60 + 59, 10.00);
  src.flat("BBB", 14 * 60, 15 * 60 + 59, 10.00);
  auto st = make_strategy(cfg, src, scen::day(), out, "");
  DayRunner run(cfg, scen::day(), out, st.get(), feed, true);
  run.session().set_macro_events(day_events());
  std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
  for(const std::string &s : src.symbols(scen::day()))
    for(const Bar &b : src.bars(s, scen::day())) by_min[b.t].push_back({s, b});
  std::vector<PlanRow> plan = src.plan(scen::day());
  size_t next = 0;
  for(int m = 240; m < 1200; m++) {
    Ts start = cal::from_et(scen::day(), m);
    std::vector<PlanRow> rows;
    while(next < plan.size() && plan[next].time <= start + 60) rows.push_back(plan[next++]);
    auto it = by_min.find(start);
    run.minute(m, it != by_min.end() ? it->second : std::vector<std::pair<std::string, Bar>>(), rows);
  }
  run.finish();
  std::vector<std::pair<std::string, std::string>> v;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "fill" && r.value("side", "") == "BUY") v.push_back({r["symbol"], r["time"].get<std::string>().substr(11, 5)});
  return v;
}

TEST(a_live_change_applies_on_the_next_cycle) {
  // off all day: BBB is bought at its 14:00 row
  auto off = buys_with_time(om(false), nullptr, osa_test::scratch("macro_off"));
  CHECK(off.size() == 2 && off[1].first == "BBB" && off[1].second < "14:15");
  // turned on at 13:50 (core.json edit, no restart): AAA (bought 13:30) keeps its exits; BBB's 14:00 row comes inside
  // the window (13:45 to 14:14) and is refused "macro_pause". The refusal is final for the row (the executor tries a
  // refused entry again only for a passing reason, and these rows come one at a time, with no plan list to try them
  // again each minute, A258), so BBB is never bought: not inside the window, and not after it
  FlipAt f;
  f.at = scen::at(13, 50);
  f.next = om(true);
  std::string out = osa_test::scratch("macro_on");
  auto on = buys_with_time(om(false), &f, out);
  CHECK(!on.empty() && on[0].first == "AAA" && on[0].second < "13:45");
  CHECK_EQ(on.size(), size_t(1));   // AAA only
  for(const auto &b : on) CHECK(b.first != "BBB");
  bool refused = false;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "refused" && r.value("symbol", "") == "BBB" &&
       r.value("reason", "").rfind("macro_pause: FOMC decision", 0) == 0)
      refused = true;
  CHECK(refused);
  // AAA's exits ran: every share bought was sold by the day's end
  int bought = 0, sold = 0;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "fill" && r.value("symbol", "") == "AAA")
      (r.value("side", "") == "BUY" ? bought : sold) += r["qty"].get<int>();
  CHECK(bought > 0 && bought == sold);
}

// a window change mid-day (core.json pause_window_min 15 -> 60 at 13:00) applies on the next cycle: BBB's 14:00 row
// is refused with the 60 minute window (13:00 to 14:59), and, as above, not bought later. AAA's 13:30 row is inside
// the new window too: nothing is bought
TEST(a_window_change_applies_on_the_next_cycle) {
  FlipAt f;
  f.at = scen::at(13, 0);
  f.next = om(true, 60);
  std::string out = osa_test::scratch("macro_win");
  auto on = buys_with_time(om(true, 15), &f, out);
  CHECK(on.empty());   // neither AAA (13:30) nor BBB (14:00)
  bool refused60 = false;
  for(const J &r : read_jsonl(out + "/journal.jsonl"))
    if(r.value("type", "") == "refused" && r.value("symbol", "") == "BBB" &&
       r.value("reason", "").find("no new entry 60 min before") != std::string::npos)
      refused60 = true;
  CHECK(refused60);
}

TEST_MAIN()
