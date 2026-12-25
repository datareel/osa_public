// SPDX-License-Identifier: GPL-3.0-or-later
// The daily report (docs/reports.md), on hand-made data roots with every number worked out by hand in the comments:
// the daily scorecard, the old OSA baseline FIFO, weekly scoring and its alerts, the go-live gate, auto pause, the
// PROD regime guard, the PROD candidate ranking and AI vs rules. Nothing here sends anything: the PROD alerts go to
// a scratch alerts.jsonl (the one alert path, as in test_health).
#include <filesystem>
#include <fstream>

#include "daily_report.h"
#include "prod_review.h"
#include "regime_guard.h"
#include "scenario.h"
#include "sip_manager.h"
#include "scorecard.h"
#include "test_main.h"
#include "trade_memory.h"

namespace fs = std::filesystem;
using namespace osa;

static void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path, std::ios::binary) << text;
}
static bool near(double a, double b) { return std::fabs(a - b) < 1e-6; }

// A core.json from the repo's production core file, renamed (and its model / limits changed when asked)
static void make_core(const std::string &data, const std::string &name, const std::string &model = "sip_rules",
                      const J &extra = J::object()) {
  J j;
  if(model == "ai_trader") read_json(std::string(OSA_BUILD_REPO) + "/cores/ai_trader/core.json", j);
  else if(model == "simple_rules") read_json(std::string(OSA_BUILD_REPO) + "/cores/public_simple/core.json", j);
  else read_json(std::string(OSA_BUILD_REPO) + "/cores/public/core.json", j);
  j["name"] = name;
  j["settings"]["max_daily_loss"] = 1000;
  for(auto it = extra.begin(); it != extra.end(); ++it) j[it.key()] = it.value();
  put(data + "/cores/" + name + "/core.json", j.dump(2) + "\n");
}
// A finished day: summary.json with the realized P&L and round trips (one trip per non-zero day unless given)
static void day(const std::string &data, const std::string &core, const std::string &d, double realized, int trips = -1) {
  if(trips < 0) trips = realized != 0 ? 1 : 0;
  J s{{"core", core}, {"day", d}, {"realized", realized}, {"round_trips", trips}, {"wins", realized > 0 ? trips : 0},
      {"losses", realized < 0 ? trips : 0}, {"fills", trips * 2}, {"refusals", 0}, {"trades", J::array()}};
  put(data + "/cores/" + core + "/" + d + "/summary.json", s.dump(1) + "\n");
}
static void ai_cost(const std::string &data, const std::string &core, const std::string &d, const std::vector<double> &costs) {
  std::string t;
  for(double c : costs) t += J{{"type", "ai"}, {"t", 0}, {"ok", true}, {"cost_usd", c}}.dump() + "\n";
  put(data + "/cores/" + core + "/" + d + "/inputs.jsonl", t);
}

// The alpha core: 11 days from Friday 11/27 to Friday 12/11 (2026; 11/26 is Thanksgiving)
//   11/27 +300 | 11/30 +100, 12/01 -50, 12/02 flat (no trade), 12/03 -40, 12/04 -30 | 12/07 +200, 12/08 -100,
//   12/09 -60, 12/10 -20, 12/11 -10
static std::string alpha_root(const std::string &name) {
  std::string d = osa_test::scratch(name);
  make_core(d, "alpha");
  put(d + "/cores/registry.json", "{\"production\": \"alpha\"}\n");
  const std::vector<std::pair<const char *, double>> v = {
      {"2026-11-27", 300}, {"2026-11-30", 100}, {"2026-12-01", -50}, {"2026-12-02", 0},   {"2026-12-03", -40}, {"2026-12-04", -30},
      {"2026-12-07", 200}, {"2026-12-08", -100}, {"2026-12-09", -60}, {"2026-12-10", -20}, {"2026-12-11", -10}};
  for(const auto &x : v) day(d, "alpha", x.first, x.second);
  return d;
}

// ---------------- A21 the daily scorecard ----------------

// 11 days, 1 flat (12/02) -> 10 traded; green 11/27, 11/30, 12/07 = 3 -> win 30%.
// Rolling 10 = the 10 trading days 11/30..12/11: 9 traded, 2 green -> 22.2%, net 100-50-40-30+200-100-60-20-10 = -10.
// Red streaks: 12/01 (1, ended by the flat 12/02), 12/03-12/04 (2), 12/08-12/11 (4) -> longest 4, now 4.
// Avg green (300+100+200)/3 = 200; avg red (-50-40-30-100-60-20-10)/7 = -310/7 = -44.2857.
// Worst -100 (12/08) = 10% of max_daily_loss 1000. Net 300+100-50-40-30+200-100-60-20-10 = 290.
TEST(scorecard_by_hand) {
  std::string d = alpha_root("rp_score");
  std::vector<DayResult> days = read_core_days(d, "alpha", "2026-12-11");
  CHECK_EQ(days.size(), size_t(11));
  Scorecard c = score_days("alpha", days, "2026-12-11", 1000);
  CHECK_EQ(c.days, 11);
  CHECK_EQ(c.traded, 10);
  CHECK_EQ(c.green, 3);
  CHECK_EQ(c.red, 7);
  CHECK_EQ(c.flat, 1);
  CHECK(near(c.win_pct, 30.0));
  CHECK_EQ(c.r10.days, 10);
  CHECK_EQ(c.r10.traded, 9);
  CHECK_EQ(c.r10.green, 2);
  CHECK(near(c.r10.win_pct, 200.0 / 9));
  CHECK(near(c.r10.net, -10));
  CHECK_EQ(c.longest_red_streak, 4);
  CHECK_EQ(c.red_streak, 4);
  CHECK(near(c.avg_green, 200));
  CHECK(near(c.avg_red, -310.0 / 7));
  CHECK(near(c.worst, -100));
  CHECK_EQ(c.worst_day, std::string("2026-12-08"));
  CHECK(near(c.worst_vs_limit_pct, 10));
  CHECK(near(c.net, 290));
  CHECK(c.have_today);
  CHECK_EQ(c.today.color(), std::string("red"));
  // as of 12/07 (a green day): the streak is 0, the longest so far 2
  Scorecard e = score_days("alpha", days, "2026-12-07", 1000);
  CHECK_EQ(e.days, 7);
  CHECK_EQ(e.red_streak, 0);
  CHECK_EQ(e.longest_red_streak, 2);
  CHECK(e.today.color() == "green");
}

// An AI core: 12/10 no trade but 1.00 of AI calls -> a red traded day of -1; 12/11 realized +5 and 2.50 + 5.00 of AI
// calls -> net -2.50, red. The cost comes from inputs.jsonl "ai" records.
TEST(ai_cost_counts_against_the_day) {
  std::string d = osa_test::scratch("rp_ai");
  make_core(d, "brain", "ai_trader");
  day(d, "brain", "2026-12-10", 0);
  ai_cost(d, "brain", "2026-12-10", {1.0});
  day(d, "brain", "2026-12-11", 5);
  ai_cost(d, "brain", "2026-12-11", {2.5, 5.0});
  std::vector<DayResult> v = read_core_days(d, "brain");
  CHECK_EQ(v.size(), size_t(2));
  CHECK(near(v[0].net, -1));
  CHECK(v[0].traded());
  CHECK_EQ(v[0].color(), std::string("red"));
  CHECK(near(v[1].realized, 5));
  CHECK(near(v[1].ai_cost, 7.5));
  CHECK(near(v[1].net, -2.5));
  Scorecard c = score_days("brain", v, "2026-12-11", 1000);
  CHECK_EQ(c.traded, 2);
  CHECK_EQ(c.red, 2);
  CHECK(near(c.win_pct, 0));
  CHECK_EQ(c.red_streak, 2);
}

// A day still in progress (no summary.json): its realized P&L is the journal rebuilt by the Session's recovery.
// BUY 100 @ 10.00, SELL 100 @ 10.25 -> +25.00
TEST(day_in_progress_from_the_journal) {
  std::string d = osa_test::scratch("rp_prog");
  make_core(d, "alpha");
  cal::Date dd;
  cal::parse_date("2026-12-11", dd);
  Ts t = cal::from_et(dd, 600);
  std::string j = J{{"type", "fill"}, {"id", 0}, {"symbol", "AAA"}, {"side", "BUY"}, {"qty", 100}, {"price", px(10.0)}, {"t", t},
                    {"purpose", "entry"}, {"tag", "b1"}}.dump() + "\n" +
                  J{{"type", "fill"}, {"id", 0}, {"symbol", "AAA"}, {"side", "SELL"}, {"qty", 100}, {"price", px(10.25)}, {"t", t + 60},
                    {"purpose", "target"}, {"tag", "t1"}}.dump() + "\n";
  put(d + "/cores/alpha/2026-12-11/journal.jsonl", j);
  DayResult r = read_day_result(d + "/cores/alpha/2026-12-11", "2026-12-11");
  CHECK(!r.finished);
  CHECK(near(r.realized, 25));
  CHECK_EQ(r.round_trips, 1);
  CHECK_EQ(r.wins, 1);
}

// ---------------- the old OSA baseline (FIFO, read only) ----------------

static std::string led(const char *t, const char *ev, const J &extra) {
  J j{{"time", t}, {"event", ev}};
  for(auto it = extra.begin(); it != extra.end(); ++it) j[it.key()] = it.value();
  return j.dump() + "\n";
}
static std::string placed(const char *t, const char *id, const char *sym, const char *side, int q) {
  return led(t, "placed", J{{"intent", J{{"ticker", sym}, {"side", side}, {"quantity", q}, {"client_order_id", id}}}});
}
static std::string filled(const char *t, const char *id, const char *sym, double q, double p) {
  return led(t, "status", J{{"client_order_id", id}, {"ticker", sym}, {"status", "FILLED"}, {"filled_qty", q}, {"filled_price", p}});
}

// 12/10 long file: AAA BUY 100 @ 10.00, BUY 100 @ 11.00, SELL 150 @ 12.00, SELL 50 @ 9.00:
//   cost 1000 + 1100 = 2100, proceeds 1800 + 450 = 2250 -> +150 (one round trip, FIFO lots emptied at the last sell);
//   DDD BUY 10 @ 5 never sold -> no round trip.
// 12/10 short file: BBB SHORT 200 @ 5.00, BUY (cover) 200 @ 5.50 -> 1000 - 1100 = -100.   Day: +50, 2 trips, up.
// 12/11: CCC BUY 10 @ 20.00, SELL 10 @ 19.00 -> -10, down.   12/09: no file (not counted).
// PROD up 1 of 2 traded days, net +40.
TEST(old_osa_baseline_fifo) {
  std::string od = osa_test::scratch("rp_osa");
  std::string paper = od + "/trading/webull/paper/";   // no-feeds-ok: the old OSA's ledger folder
  put(paper + "2026-12-10.jsonl", placed("2026-12-10T09:40:00", "a1", "AAA", "BUY", 100) + filled("2026-12-10T09:40:05", "a1", "AAA", 100, 10.0) +
                                      placed("2026-12-10T09:45:00", "a2", "AAA", "BUY", 100) + filled("2026-12-10T09:45:05", "a2", "AAA", 100, 11.0) +
                                      placed("2026-12-10T09:46:00", "d1", "DDD", "BUY", 10) + filled("2026-12-10T09:46:05", "d1", "DDD", 10, 5.0) +
                                      placed("2026-12-10T10:00:00", "a3", "AAA", "SELL", 150) + filled("2026-12-10T10:00:05", "a3", "AAA", 150, 12.0) +
                                      placed("2026-12-10T11:00:00", "a4", "AAA", "SELL", 50) + filled("2026-12-10T11:00:05", "a4", "AAA", 50, 9.0));
  put(paper + "2026-12-10_short.jsonl", placed("2026-12-10T09:50:00", "s1", "BBB", "SHORT", 200) + filled("2026-12-10T09:50:05", "s1", "BBB", 200, 5.0) +
                                            placed("2026-12-10T10:30:00", "s2", "BBB", "BUY", 200) + filled("2026-12-10T10:30:05", "s2", "BBB", 200, 5.5));
  put(paper + "2026-12-11.jsonl", placed("2026-12-11T09:40:00", "c1", "CCC", "BUY", 10) + filled("2026-12-11T09:40:05", "c1", "CCC", 10, 20.0) +
                                      placed("2026-12-11T09:50:00", "c2", "CCC", "SELL", 10) + filled("2026-12-11T09:50:05", "c2", "CCC", 10, 19.0));
  std::vector<TradeRecord> trips = old_osa_round_trips(paper + "2026-12-10.jsonl", "production", "", "2026-12-10");
  CHECK_EQ(trips.size(), size_t(1));
  CHECK(near(trips[0].pnl, 150));
  std::vector<TradeRecord> sh = old_osa_round_trips(paper + "2026-12-10_short.jsonl", "production", "", "2026-12-10");
  CHECK_EQ(sh.size(), size_t(1));
  CHECK(near(sh[0].pnl, -100));
  Baseline b = old_osa_baseline(od, "", {"2026-12-09", "2026-12-10", "2026-12-11"}, "PROD");
  CHECK_EQ(b.days, 2);
  CHECK_EQ(b.traded, 2);
  CHECK_EQ(b.up, 1);
  CHECK_EQ(b.down, 1);
  CHECK(near(b.net, 40));
  CHECK_EQ(b.by_day["2026-12-10"]["trips"].get<int>(), 2);
  CHECK(b.line().rfind("PROD up 1 of 2 traded days", 0) == 0);
  // the memory seed reads the short file too (CHANGELOG A61): AAA 12/10, BBB 12/10 (short), CCC 12/11
  TradeMemory mem(od + "/mem/trades.jsonl");
  SeedResult r = seed_from_old_osa(mem, od, {"production"});
  CHECK_EQ(r.trades, 3);
}

// The report over a root: the production core first, an "all cores" line summing by day, the hold cores noted,
// a refused core.json noted. Read only: nothing is written into the root.
TEST(report_is_read_only_and_sums_all_cores) {
  std::string d = alpha_root("rp_all");
  make_core(d, "brain", "ai_trader");
  day(d, "brain", "2026-12-11", 5);
  ai_cost(d, "brain", "2026-12-11", {2.5, 5.0});
  J hold;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_public/core.json", hold);
  hold["name"] = "tamx";
  put(d + "/cores/tamx/core.json", hold.dump(2));
  // A407: the hold core's own line. Two evening steps the week before, two this week, one after the report's day
  auto step = [](const char *day, double equity, double realized, double unrealized, int open) {
    return J{{"type", "equity"}, {"day", day}, {"equity", equity}, {"realized", realized}, {"unrealized", unrealized},
             {"positions_open", open}}.dump() + "\n";
  };
  put(d + "/cores/tamx/hold/journal.jsonl", step("2026-12-03", 50100, 0, 100, 2) + step("2026-12-04", 50200, 0, 200, 3) +
                                                step("2026-12-10", 50150, 50, 100, 3) + step("2026-12-11", 49900, 20, -120, 2) +
                                                step("2026-12-14", 99999, 0, 0, 9));
  put(d + "/cores/tamx/hold/book.json",
      J{{"settings", J{{"virtual_cash", 50000.0}}},
        {"closed", J::array({J{{"symbol", "AAA"}, {"closed", "2026-12-10"}, {"invested", 1000}, {"realized", 500000}},
                             J{{"symbol", "BBB"}, {"closed", "2026-12-11"}, {"invested", 1000}, {"realized", -300000}},
                             J{{"symbol", "CCC"}, {"closed", "2026-12-11"}, {"invested", 0}, {"realized", 0}},     // never bought
                             J{{"symbol", "DDD"}, {"closed", "2026-12-14"}, {"invested", 1000}, {"realized", 1}}})}}.dump());
  std::vector<std::string> before;
  for(auto &e : fs::recursive_directory_iterator(d)) before.push_back(e.path().string());
  ReportOptions o{d, d + "/no_osa", ""};
  J r = build_daily_report(o);
  std::vector<std::string> after;
  for(auto &e : fs::recursive_directory_iterator(d)) after.push_back(e.path().string());
  CHECK(before == after);
  CHECK_EQ(r["day"].get<std::string>(), std::string("2026-12-11"));
  CHECK_EQ(r["production"].get<std::string>(), std::string("alpha"));
  CHECK(r["cores"].contains("alpha") && r["cores"].contains("brain") && !r["cores"].contains("tamx"));
  // all cores on 12/11: alpha -10 + brain (5 - 7.5) = -12.50; net over the run 290 - 2.5 = 287.50
  CHECK(near(r["all"]["today"]["net"].get<double>(), -12.5));
  CHECK(near(r["all"]["net"].get<double>(), 287.5));
  std::string text = render_report_text(r);
  CHECK(text.find("alpha [PROD]") != std::string::npos);
  const J &h = r["hold_cores"]["tamx"];
  CHECK(near(h["day_change"].get<double>(), -250));
  CHECK(near(h["week_change"].get<double>(), -300));   // against 12/04
  CHECK(near(h["total"].get<double>(), -100));
  CHECK_EQ(h["wins"].get<int>(), 1);
  CHECK_EQ(h["losses"].get<int>(), 1);
  CHECK(text.find("day -250.00, week -300.00, since the start -100.00 (equity 49900.00); 2 open -120.00, closed 1 won / 1 lost, "
                  "realized +20.00") != std::string::npos);
}

// ---------------- A21 weekly scoring, alerts, the go-live gate ----------------

// Two red weeks: 11/30-12/04 every day -10 (week -50); 12/07 +5, 12/08 -20, 12/09 -20, 12/10 -20, 12/11 -1
// (week 5 - 61 = -56).
static void two_red_weeks(const std::string &d, const std::string &core) {
  const std::vector<std::pair<const char *, double>> v = {
      {"2026-11-30", -10}, {"2026-12-01", -10}, {"2026-12-02", -10}, {"2026-12-03", -10}, {"2026-12-04", -10},
      {"2026-12-07", 5},   {"2026-12-08", -20}, {"2026-12-09", -20}, {"2026-12-10", -20}, {"2026-12-11", -1}};
  for(const auto &x : v) day(d, core, x.first, x.second);
}
static bool has_key(const std::vector<ScoreAlert> &a, const std::string &k) {
  for(const ScoreAlert &x : a)
    if(x.key == k) return true;
  return false;
}

TEST(weekly_score_alerts_and_the_gate) {
  std::string d = osa_test::scratch("rp_week");
  make_core(d, "gamma");
  two_red_weeks(d, "gamma");
  std::vector<DayResult> days = read_core_days(d, "gamma");
  CoreConfig cfg;
  std::vector<std::string> e;
  CHECK(load_core_file(d + "/cores/gamma/core.json", cfg, e));
  // as of Friday 12/04: week 11/30 complete and red (-50); 5 red days in a row; 1 red week in a row -> gate pass
  Scorecard a = score_days("gamma", days, "2026-12-04", 1000);
  CHECK_EQ(a.weeks.size(), size_t(1));
  CHECK(near(a.weeks[0].net, -50));
  CHECK(a.weeks[0].complete);
  CHECK_EQ(a.weeks[0].color(), std::string("red"));
  CHECK_EQ(a.red_weeks_in_row, 1);
  std::vector<ScoreAlert> al = score_alerts(a, true);
  CHECK(has_key(al, "red_day:gamma:2026-12-04"));
  CHECK(has_key(al, "red_days_3:gamma:2026-12-04"));
  CHECK(has_key(al, "red_week:gamma:2026-11-30"));
  CHECK(!has_key(al, "review_core:gamma:2026-11-30"));
  CHECK_EQ(gate_from_scorecard(a, cfg, true, 0).status, std::string("pass"));
  // as of Thursday 12/10: 3 red days in a row (12/08-12/10); the week of 12/07 is not complete: no week alerts
  Scorecard b = score_days("gamma", days, "2026-12-10", 1000);
  CHECK_EQ(b.red_streak, 3);
  CHECK(!b.weeks.back().complete);
  std::vector<ScoreAlert> bl = score_alerts(b, true);
  CHECK_EQ(bl.size(), size_t(2));
  CHECK(has_key(bl, "red_days_3:gamma:2026-12-10"));
  // as of 12/09: only 2 in a row -> a red day alert, no 3-red-days alert
  std::vector<ScoreAlert> cl = score_alerts(score_days("gamma", days, "2026-12-09", 1000), true);
  CHECK_EQ(cl.size(), size_t(1));
  CHECK(has_key(cl, "red_day:gamma:2026-12-09"));
  // as of Friday 12/11: week 12/07 complete at -56, the 2nd red week in a row -> "review this core", gate fail
  Scorecard c = score_days("gamma", days, "2026-12-11", 1000);
  CHECK(near(c.weeks.back().net, -56));
  CHECK_EQ(c.red_weeks, 2);
  CHECK_EQ(c.red_weeks_in_row, 2);
  CHECK_EQ(c.red_streak, 4);
  std::vector<ScoreAlert> dl = score_alerts(c, true);
  CHECK_EQ(dl.size(), size_t(4));
  CHECK(has_key(dl, "red_week:gamma:2026-12-07"));
  CHECK(has_key(dl, "review_core:gamma:2026-12-07"));
  for(const ScoreAlert &x : dl)
    if(x.key.rfind("review_core", 0) == 0) CHECK(x.text.find("review this core") != std::string::npos);
  GateStatus g = gate_from_scorecard(c, cfg, true, 0);
  CHECK_EQ(g.status, std::string("fail"));
  CHECK_EQ(g.red_weeks_in_row, 2);
  // the file: written, read back, and promote refuses a failing core
  CHECK(write_gate(d, g));
  GateStatus back;
  CHECK(read_gate(d, "gamma", back));
  CHECK_EQ(back.status, std::string("fail"));
  CHECK_EQ(back.day, std::string("2026-12-11"));
  std::string why;
  CHECK(!gate_allows_promote(d, "gamma", why));
  CHECK(why.find("fails the go-live gate") != std::string::npos);
  CHECK(gate_allows_promote(d, "nobody", why));   // never scored: allowed, and said so
  CHECK(why.find("never scored") != std::string::npos);
  // a green week after it clears the gate: + 100 on Monday 12/14 .. Friday 12/18 complete green
  for(const char *x : {"2026-12-14", "2026-12-15", "2026-12-16", "2026-12-17", "2026-12-18"}) day(d, "gamma", x, 20);
  Scorecard f = score_days("gamma", read_core_days(d, "gamma"), "2026-12-18", 1000);
  CHECK_EQ(f.red_weeks_in_row, 0);
  CHECK_EQ(gate_from_scorecard(f, cfg, true, 0).status, std::string("pass"));
}

// The same red data on the PROD core and a dev core: only the PROD core's alerts reach the alert path (each key once,
// a second apply adds nothing); the dev core's are report lines; both get a gate file (both fail: 2 red weeks).
TEST(prod_alerts_pushed_dev_alerts_report_only) {
  std::string d = osa_test::scratch("rp_push");
  make_core(d, "prodc");
  make_core(d, "devc");
  put(d + "/cores/registry.json", "{\"production\": \"prodc\"}\n");
  two_red_weeks(d, "prodc");
  two_red_weeks(d, "devc");
  ReportOptions o{d, d + "/no_osa", "2026-12-11", 1797000000};
  J r = build_daily_report(o);
  CHECK_EQ(r["alerts"].size(), size_t(8));   // 4 each
  std::string out = osa_test::scratch("rp_push_out");
  AlertLog log(out + "/var/alerts.jsonl");
  ApplyResult a = apply_daily_report(r, out, &log, 1797000000);
  CHECK_EQ(a.pushed, 4);
  CHECK_EQ(a.report_only, 4);
  CHECK_EQ(a.gates, 2);
  std::vector<J> lines = read_jsonl(out + "/var/alerts.jsonl");
  CHECK_EQ(lines.size(), size_t(4));
  for(const J &x : lines) CHECK(x["key"].get<std::string>().find(":prodc:") != std::string::npos);
  ApplyResult again = apply_daily_report(r, out, &log, 1797000100);
  CHECK_EQ(again.pushed, 0);
  CHECK_EQ(read_jsonl(out + "/var/alerts.jsonl").size(), size_t(4));
  GateStatus gp, gd;
  CHECK(read_gate(out, "prodc", gp) && read_gate(out, "devc", gd));
  CHECK(gp.production && !gd.production);
  CHECK_EQ(gd.status, std::string("fail"));
  // the report text puts the PROD review first and marks the dev lines report only
  std::string text = render_report_text(r);
  CHECK(text.find("PROD review: prodc") < text.find("Scorecards"));
  CHECK(text.find("[report only] core devc: review this core") != std::string::npos);
  CHECK(text.find("[PROD alert] PROD core prodc: review this core") != std::string::npos);
  // the source data root was not written by build_daily_report
  CHECK(!fs::exists(d + "/var/alerts.jsonl"));
  CHECK(!fs::exists(gate_path(d, "prodc")));
}

// auto_pause_after_red_weeks: only the PROD core, only when set (> 0), only at that many red weeks in a row
TEST(auto_pause_prod_only_and_only_when_set) {
  CoreConfig on, off;
  on.auto_pause_after_red_weeks = 2;
  GateStatus two, one;
  two.red_weeks_in_row = 2;
  one.red_weeks_in_row = 1;
  std::string why;
  CHECK(auto_pause_due(on, true, &two, why));
  CHECK(why.find("auto pause") != std::string::npos);
  CHECK(!auto_pause_due(on, true, &one, why));     // not yet
  CHECK(!auto_pause_due(on, false, &two, why));    // a dev core never pauses
  CHECK(!auto_pause_due(off, true, &two, why));    // off (0, the default)
  CHECK(!auto_pause_due(on, true, nullptr, why));  // no gate status: no pause (a missing input is not a refusal)
  // the gate file says it
  std::string d = osa_test::scratch("rp_pause");
  make_core(d, "p", "sip_rules", J{{"auto_pause_after_red_weeks", 2}});
  make_core(d, "q", "sip_rules", J{{"auto_pause_after_red_weeks", 2}});
  put(d + "/cores/registry.json", "{\"production\": \"p\"}\n");
  two_red_weeks(d, "p");
  two_red_weeks(d, "q");
  J r = build_daily_report(ReportOptions{d, "", "2026-12-11", 0});
  CHECK(r["cores"]["p"]["gate"]["auto_pause"]["paused"].get<bool>());
  CHECK(!r["cores"]["q"]["gate"]["auto_pause"]["paused"].get<bool>());
}

// The default auto pause rule (default, owner may change): not set in core.json, the production core is flagged
// (shadow guard, alert) at 2 red weeks in virtual and paused in paper / live; an explicit value wins (0 off, N on).
// A pause holds until the owner clears it (osa core clear-pause), then needs a new red week to pause again.
TEST(auto_pause_default_flag_in_virtual_on_in_paper_and_clear) {
  CoreConfig c;
  c.name = "p";
  GateStatus two, one, three;
  two.red_weeks_in_row = 2;
  one.red_weeks_in_row = 1;
  three.red_weeks_in_row = 3;
  std::string why;
  CHECK_EQ(c.auto_pause_after_red_weeks, -1);   // not set
  // virtual, not set: a flag only
  CHECK(auto_pause_mode(c, true, &two, nullptr, why) == PauseMode::Flag);
  CHECK(why.find("flag only in virtual") != std::string::npos);
  CHECK(!auto_pause_due(c, true, &two, why));
  CHECK(auto_pause_mode(c, true, &one, nullptr, why) == PauseMode::None);
  CHECK(auto_pause_mode(c, false, &two, nullptr, why) == PauseMode::None);   // a dev core: never
  std::vector<EntryGuard> gv = entry_guards_for(c, true, Regime(), &two);
  CHECK(gv.size() == 1 && gv[0].kind == "auto_pause" && !gv[0].enforce);
  // paper (and live), not set: paused
  c.run_mode = RunMode::Paper;
  CHECK(auto_pause_mode(c, true, &two, nullptr, why) == PauseMode::Enforce);
  CHECK(auto_pause_due(c, true, &two, why));
  std::vector<EntryGuard> gp = entry_guards_for(c, true, Regime(), &two);
  CHECK(gp.size() == 1 && gp[0].kind == "auto_pause" && gp[0].enforce);
  c.run_mode = RunMode::Live;
  CHECK(auto_pause_mode(c, true, &two, nullptr, why) == PauseMode::Enforce);
  // an explicit value wins: 0 off in live, 3 on in virtual
  c.auto_pause_after_red_weeks = 0;
  CHECK(auto_pause_mode(c, true, &three, nullptr, why) == PauseMode::None);
  c.run_mode = RunMode::Virtual;
  c.auto_pause_after_red_weeks = 3;
  CHECK(auto_pause_mode(c, true, &two, nullptr, why) == PauseMode::None);
  CHECK(auto_pause_mode(c, true, &three, nullptr, why) == PauseMode::Enforce);
  // held until cleared: the pause file keeps it even when the gate no longer shows the red weeks
  std::string d = osa_test::scratch("rp_pause_clear");
  c.auto_pause_after_red_weeks = -1;
  c.run_mode = RunMode::Paper;
  std::string w;
  CHECK(!clear_auto_pause(d, "p", scen::at(9, 0), w));   // nothing to clear
  AutoPauseState st;
  st.paused = true;
  st.since = "2026-12-11T09:00:00-05:00";
  st.why = "auto pause: 2 red weeks";
  st.red_weeks = 2;
  CHECK(write_auto_pause(d, "p", st));
  GateStatus g;
  g.core = "p";
  g.red_weeks_in_row = 2;
  CHECK(write_gate(d, g));
  AutoPauseState rd;
  CHECK(read_auto_pause(d, "p", rd) && rd.paused);
  CHECK(auto_pause_mode(c, true, &one, &rd, why) == PauseMode::Enforce);
  CHECK(why.find("clear-pause p") != std::string::npos);
  CHECK(clear_auto_pause(d, "p", scen::at(9, 5), w));
  CHECK(read_auto_pause(d, "p", rd) && !rd.paused && rd.cleared && rd.red_weeks == 2);
  CHECK(auto_pause_mode(c, true, &two, &rd, why) == PauseMode::None);       // the same red weeks: not again
  CHECK(auto_pause_mode(c, true, &three, &rd, why) == PauseMode::Enforce);  // a new red week: paused again
  CHECK(!clear_auto_pause(d, "p", scen::at(9, 6), w));                       // already cleared
}

// The PROD review: the day's trades, every refused entry by reason (journal and decisions, each symbol/reason
// once), and the journal against the virtual broker's end-of-day books
TEST(prod_review_refusals_and_reconcile) {
  std::string d = osa_test::scratch("rp_review");
  make_core(d, "alpha");
  put(d + "/cores/registry.json", "{\"production\": \"alpha\"}\n");
  cal::Date dd;
  cal::parse_date("2026-12-11", dd);
  Ts t = cal::from_et(dd, 600);
  auto fill = [&](const char *side, int q, double p, int dt) {
    return J{{"type", "fill"}, {"id", 0}, {"symbol", "AAA"}, {"side", side}, {"qty", q}, {"price", px(p)}, {"t", t + dt},
             {"purpose", "entry"}, {"tag", ""}}.dump() + "\n";
  };
  auto refused = [&](const char *sym, const char *why) {
    return J{{"type", "refused"}, {"symbol", sym}, {"side", "BUY"}, {"purpose", "entry"}, {"qty", 10}, {"reason", why}}.dump() + "\n";
  };
  // BUY 100 @ 10, SELL 100 @ 10.50 -> +50; refusals: BBB and CCC max_open_positions (journal; CCC also in decisions),
  // DDD Day_Trade_Score (decisions only). Snapshot: realized 50, 1 closed, flat.
  std::string folder = d + "/cores/alpha/2026-12-11";
  std::string snap = J{{"type", "snapshot"}, {"cash", 0}, {"realized", px(50)}, {"entries", 1}, {"losses", 0}, {"closed", 1},
                       {"positions", J::object()}}.dump() + "\n";
  put(folder + "/journal.jsonl", fill("BUY", 100, 10, 0) + refused("BBB", "max_open_positions reached") +
                                     refused("CCC", "max_open_positions reached") + fill("SELL", 100, 10.5, 60) + snap);
  put(folder + "/decisions.jsonl",
      J{{"symbol", "CCC"}, {"result", "refused"}, {"why", "max_open_positions reached"}}.dump() + "\n" +
          J{{"symbol", "DDD"}, {"result", "refused"}, {"why", "Day_Trade_Score under min_day_trade_score"}}.dump() + "\n");
  put(folder + "/summary.json", J{{"realized", 50.0}, {"round_trips", 1}, {"wins", 1}, {"losses", 0},
                                  {"trades", J::array({J{{"symbol", "AAA"}, {"pnl", 50.0}}})}}.dump());
  J r = build_daily_report(ReportOptions{d, "", "2026-12-11", 0});
  const J &pr = r["prod_review"];
  CHECK_EQ(pr["core"].get<std::string>(), std::string("alpha"));
  CHECK_EQ(pr["trades"].size(), size_t(1));
  CHECK_EQ(pr["refused"]["max_open_positions reached"].get<int>(), 2);
  CHECK_EQ(pr["refused"]["Day_Trade_Score under min_day_trade_score"].get<int>(), 1);
  CHECK(pr["reconcile"]["ok"].get<bool>());
  // the broker's books disagree (a summary that says 2 trips, a snapshot holding 5 shares): each difference listed
  put(folder + "/summary.json", J{{"realized", 50.0}, {"round_trips", 2}}.dump());
  std::string bad = J{{"type", "snapshot"}, {"realized", px(40)}, {"closed", 1}, {"positions", J{{"AAA", J{{"qty", 5}}}}}}.dump() + "\n";
  put(folder + "/journal.jsonl", fill("BUY", 100, 10, 0) + fill("SELL", 100, 10.5, 60) + bad);
  VirtualSnapshotReader vb;
  J rc = reconcile_day(folder, "alpha", "2026-12-11", vb);
  CHECK(!rc["ok"].get<bool>());
  CHECK_EQ(rc["differences"].size(), size_t(3));   // realized 50 vs 40, AAA 0 vs 5, summary trips 2 vs 1
}

// A408: refusals that differ only in the ticker, the numbers or the adjustments after ";" are one reason
TEST(prod_review_groups_reasons_by_kind) {
  std::string d = osa_test::scratch("rp_kinds");
  make_core(d, "alpha");
  put(d + "/cores/registry.json", "{\"production\": \"alpha\"}\n");
  std::string lines;
  for(int i = 0; i < 40; i++) {
    std::string s = std::string("Q") + char('A' + i / 26) + char('A' + i % 26);
    lines += J{{"type", "refused"}, {"symbol", s}, {"purpose", "entry"},
               {"reason", s + " is " + std::to_string(i) + ".5% from its entry; stop moved to " + std::to_string(i)}}.dump() + "\n";
  }
  put(d + "/cores/alpha/2026-12-11/journal.jsonl", lines);
  J r = build_daily_report(ReportOptions{d, "", "2026-12-11", 0});
  CHECK_EQ(r["prod_review"]["refused"].size(), size_t(1));
  CHECK_EQ(r["prod_review"]["refused"]["(ticker) is N% from its entry"].get<int>(), 40);
}

// What the filters saved or cost on the report's day, from the learning tables' refused_value_by_day.csv (a fixture):
// alpha's saved filters -1.500 R (2 scored) and -2.000 R (2) -> saved 3.50 R (4); its cost filter +2.000 R (1) -> cost
// 2.00 R (1); the unscored row and the day before count for nothing. beta's only filter is even: 0 and 0
TEST(report_reads_what_the_filters_saved) {
  std::string d = osa_test::scratch("rp_filters");
  make_core(d, "alpha");
  CHECK(build_daily_report(ReportOptions{d, "", "2026-12-11", 0})["filters"].is_null());   // no learning tables
  put(d + "/learning/refused_value_by_day.csv",
      "day,core,reason,refused,scored,sum_r,avg_r,sum_dollars,verdict\n"
      "2026-12-10,alpha,no news,5,5,9.000,1.800,,cost\n"
      "2026-12-11,alpha,low volume,1,0,,,,unscored\n"
      "2026-12-11,alpha,no news,1,1,2.000,2.000,,cost\n"
      "2026-12-11,alpha,\"spread, wide\",3,2,-1.500,-0.750,,saved\n"
      "2026-12-11,alpha,waiting: volume floor,2,2,-2.000,-1.000,-200.00,saved\n"
      "2026-12-11,beta,max_open_positions reached,1,1,0.000,0.000,,even\n");
  J r = build_daily_report(ReportOptions{d, "", "2026-12-11", 0});
  CHECK(near(r["filters"]["alpha"]["saved_r"].get<double>(), 3.5));
  CHECK_EQ(r["filters"]["alpha"]["saved_n"].get<int>(), 4);
  CHECK(near(r["filters"]["alpha"]["cost_r"].get<double>(), 2.0));
  CHECK_EQ(r["filters"]["alpha"]["cost_n"].get<int>(), 1);
  const std::string text = render_report_text(r);
  CHECK(text.find("\n  alpha: filters: saved 3.50 R (4), cost 2.00 R (1)\n") != std::string::npos);
  CHECK(text.find("\n  beta: filters: saved 0.00 R (0), cost 0.00 R (0)\n") != std::string::npos);
  // a day the learning job has not reached yet
  CHECK(render_report_text(build_daily_report(ReportOptions{d, "", "2026-12-12", 0})).find("none for this day in the learning tables yet") != std::string::npos);
}

// ---------------- A22 the PROD regime guard ----------------

static Regime regime_of(RegimeLabel l) {
  Regime r;
  r.label = l;
  r.why = "test";
  return r;
}

TEST(regime_matches_table) {
  CoreConfig c;
  c.name = "x";
  std::string why;
  c.regime = "any";
  CHECK(regime_matches(c, regime_of(RegimeLabel::Bear), why));
  c.regime = "bull";
  CHECK(regime_matches(c, regime_of(RegimeLabel::Bull), why));
  CHECK(!regime_matches(c, regime_of(RegimeLabel::Bear), why));
  CHECK(why.find("declares bull but the market is bear") != std::string::npos);
  CHECK(!regime_matches(c, regime_of(RegimeLabel::Neutral), why));
  CHECK(regime_matches(c, regime_of(RegimeLabel::Unknown), why));   // unknown: never a refusal by itself
  CHECK(why.find("not enforced") != std::string::npos);
  c.regime = "neutral";
  CHECK(regime_matches(c, regime_of(RegimeLabel::Neutral), why));
  c.regime = "bear";
  CHECK(regime_matches(c, regime_of(RegimeLabel::Bear), why));
  CHECK(!regime_matches(c, regime_of(RegimeLabel::Bull), why));
  // the guards: PROD enforced, a dev core shadow (or enforce with regime_filter enforce), auto pause PROD only
  c.regime = "bull";
  c.auto_pause_after_red_weeks = 2;
  GateStatus red2;
  red2.red_weeks_in_row = 2;
  std::vector<EntryGuard> p = entry_guards_for(c, true, regime_of(RegimeLabel::Bear), &red2);
  CHECK_EQ(p.size(), size_t(2));
  CHECK(p[0].kind == "prod_regime_guard" && !p[0].enforce);   // A285: a warning by default (prod_regime_filter shadow)
  c.prod_regime_filter = "enforce";
  p = entry_guards_for(c, true, regime_of(RegimeLabel::Bear), &red2);
  CHECK(p[0].kind == "prod_regime_guard" && p[0].enforce);
  CHECK(p[1].kind == "auto_pause" && p[1].enforce);
  std::vector<EntryGuard> dv = entry_guards_for(c, false, regime_of(RegimeLabel::Bear), &red2);
  CHECK_EQ(dv.size(), size_t(1));
  CHECK(dv[0].kind == "regime_guard" && !dv[0].enforce);
  c.regime_filter = "enforce";
  CHECK(entry_guards_for(c, false, regime_of(RegimeLabel::Bear), nullptr)[0].enforce);
  CHECK(entry_guards_for(c, true, regime_of(RegimeLabel::Bull), nullptr).empty());
}

// One day through the same DayRunner as run_day, with entry guards set from minute `guard_from` on
static DaySummary run_guarded(const CoreConfig &cfg, scen::Source &src, const std::string &out, int guard_from,
                              const std::vector<EntryGuard> &guards) {
  std::unique_ptr<Strategy> st = make_strategy(cfg, src, scen::day(), out, "");
  DayRunner run(cfg, scen::day(), out, st.get(), nullptr, true);
  std::map<Ts, std::vector<std::pair<std::string, Bar>>> by_min;
  for(const std::string &s : src.symbols(scen::day()))
    for(const Bar &b : src.bars(s, scen::day())) by_min[b.t].push_back({s, b});
  std::vector<PlanRow> plan = src.plan(scen::day());
  size_t next = 0;
  static const std::vector<std::pair<std::string, Bar>> none;
  for(int m = 240; m < 1200; m++) {
    if(m == guard_from) run.session().set_entry_guards(guards);
    Ts start = cal::from_et(scen::day(), m);
    std::vector<PlanRow> rows;
    while(next < plan.size() && plan[next].time <= start + 60) rows.push_back(plan[next++]);
    auto it = by_min.find(start);
    run.minute(m, it != by_min.end() ? it->second : none, rows);
  }
  return run.finish();
}

// open_momentum declared bull on a bear day. TEST: row 09:36 (buy 10.00, stop 9.50), bought 500 @ 10.00 at 09:37
// (risk 250 / 0.50); 10:30 trades down through the stop: SELL 500 @ 9.50 = -250. NEW: row 10:00 (buy 5.00, stop
// 4.80), flat 5.00 all day: unguarded it is bought (1250 = 250 / 0.20).
static scen::Source guard_day() {
  scen::Source src;
  src.row(9, 36, 5, "TEST", 10.00, 9.50, 11.00, 12.00);
  src.row(10, 0, 0, "NEW", 5.00, 4.80, 5.60, 5.60);
  src.bar("TEST", 9, 36, 10.20, 10.30, 10.10, 10.20);
  src.bar("TEST", 9, 37, 10.10, 10.10, 9.95, 10.00);
  src.flat("TEST", 9 * 60 + 38, 10 * 60 + 29, 10.10);
  src.bar("TEST", 10, 30, 9.60, 9.60, 9.40, 9.45);
  src.flat("TEST", 10 * 60 + 31, 15 * 60 + 59, 9.45);
  src.flat("NEW", 9 * 60 + 30, 15 * 60 + 59, 5.00);
  return src;
}
static int count_type(const std::string &path, const std::string &type, const std::string &field = "", const std::string &prefix = "") {
  int n = 0;
  for(const J &r : read_jsonl(path))
    if(r.value("type", "") == type && (field.empty() || r.value(field, "").rfind(prefix, 0) == 0)) n++;
  return n;
}

TEST(prod_regime_guard_opens_nothing_but_exits) {
  CoreConfig cfg = scen::core("open_momentum");
  cfg.regime = "bull";
  cfg.prod_regime_filter = "enforce";   // A285: the guard as it was (the default is a warning now)
  std::vector<EntryGuard> prod = entry_guards_for(cfg, true, regime_of(RegimeLabel::Bear), nullptr);
  CHECK_EQ(prod.size(), size_t(1));
  // unguarded: both are bought
  {
    scen::Source src = guard_day();
    std::string out = osa_test::scratch("rg_free");
    run_guarded(cfg, src, out, -1, {});
    std::vector<std::string> f = scen::fills(out);
    CHECK(std::find(f.begin(), f.end(), "BUY 500@10.0 b1") != f.end());
    bool nw = false;
    for(const std::string &x : f) nw = nw || x.rfind("BUY 1250@5.0", 0) == 0;
    CHECK(nw);
  }
  // guarded from the day's start: no entry order at all, the entries refused by the guard
  {
    scen::Source src = guard_day();
    std::string out = osa_test::scratch("rg_all");
    DaySummary s = run_guarded(cfg, src, out, 240, prod);
    CHECK(scen::fills(out).empty());
    CHECK_EQ(count_type(out + "/journal.jsonl", "order"), 0);
    CHECK(count_type(out + "/journal.jsonl", "refused", "reason", "prod_regime_guard: open_momentum declares bull but the market is bear") >= 2);
    CHECK_EQ(count_type(out + "/decisions.jsonl", "entry_guard"), 2);   // one per symbol
    CHECK_EQ(s.round_trips, 0);
  }
  // guarded from 09:50 (the core became PROD with TEST held): NEW is never bought, TEST still exits at its stop
  {
    scen::Source src = guard_day();
    std::string out = osa_test::scratch("rg_held");
    DaySummary s = run_guarded(cfg, src, out, 9 * 60 + 50, prod);
    std::vector<std::string> want = {"BUY 500@10.0 b1", "SELL 500@9.5 sl"};
    CHECK(scen::fills(out) == want);
    CHECK_EQ(s.realized, px(-250));
    CHECK_EQ(count_type(out + "/journal.jsonl", "refused", "reason", "prod_regime_guard:"), 1);   // NEW
  }
}

// A dev core in the same mismatch trades as if unguarded and logs a shadow record per symbol
TEST(dev_core_trades_with_a_shadow_record) {
  CoreConfig cfg = scen::core("open_momentum");
  cfg.regime = "bull";
  std::vector<EntryGuard> dev = entry_guards_for(cfg, false, regime_of(RegimeLabel::Bear), nullptr);
  CHECK(!dev.empty() && !dev[0].enforce);
  scen::Source src = guard_day();
  std::string out = osa_test::scratch("rg_dev");
  run_guarded(cfg, src, out, 240, dev);
  std::vector<std::string> f = scen::fills(out);
  CHECK(std::find(f.begin(), f.end(), "BUY 500@10.0 b1") != f.end());
  CHECK_EQ(count_type(out + "/journal.jsonl", "refused", "reason", "regime_guard"), 0);
  int shadow = 0;
  for(const J &r : read_jsonl(out + "/decisions.jsonl"))
    if(r.value("type", "") == "entry_guard" && r.value("mode", "") == "shadow") shadow++;
  CHECK_EQ(shadow, 2);   // TEST and NEW
}

// The guard sits in the Session, so every model's entries meet it: a short sale is refused too, an exit is not
TEST(guard_holds_short_sales_not_exits) {
  CoreConfig cfg = scen::core("short_bias");
  Session s(cfg, "", scen::day());
  s.set_entry_guards({EntryGuard{"prod_regime_guard", true, "declares bear but the market is bull"}});
  OrderIntent o;
  o.symbol = "SSS";
  o.side = Side::Short;
  o.type = OrderType::Limit;
  o.qty = 10;
  o.limit = px(5);
  o.purpose = Purpose::Entry;
  SubmitResult r = s.submit(o, scen::at(10, 0));
  CHECK(!r.ok);
  CHECK(r.reason.rfind("prod_regime_guard:", 0) == 0);
  OrderIntent x = o;
  x.side = Side::Sell;
  x.purpose = Purpose::Exit;
  CHECK(s.submit(x, scen::at(10, 0)).reason != r.reason);   // an exit is checked for shares held, not by the guard
}

// The manager: the production core "a" (bull) and a dev core "b" (bull) on a bear day. a opens nothing and its guard
// goes to the alert path once; b trades; at the day end the report, both gate files and the PROD review are written.
TEST(manager_prod_guard_and_day_end) {
  std::string osa = osa_test::scratch("rg_mgr_osa"), prod_root = osa_test::scratch("rg_mgr_prod_root");
  fs::create_directories(osa + "/cores/x/screeners/sip/reports");
  put(osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv",
      "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n"
      "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\n");
  J a = J::array();
  for(int m = 9 * 60 + 30; m < 16 * 60; m++) {
    time_t tt = cal::from_et(scen::day(), m);
    char iso[32];
    strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
    a.push_back(J{{"t", iso}, {"o", 10.0}, {"h", 10.0}, {"l", 10.0}, {"c", 10.0}, {"v", 100}});
  }
  put(osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json", a.dump());
  for(const char *n : {"a", "b"}) {
    J j;
    read_json(std::string(OSA_BUILD_REPO) + "/cores/open_momentum/core.json", j);
    j["name"] = n;
    j["osa_core"] = "x";
    j["regime"] = "bull";
    j["prod_regime_filter"] = "enforce";   // A285: the guard as it was (a warning by default)
    put(prod_root + "/cores/" + n + "/core.json", j.dump(2));
  }
  put(prod_root + "/cores/registry.json", "{\"production\": \"a\"}\n");
  Regime bear = regime_of(RegimeLabel::Bear);
  bear.day = "2026-12-11";
  put(prod_root + "/regime/2026-12-11.json", bear.to_json().dump());
  ManagerOptions o;
  o.prod_data = prod_root;
  o.osa_data = osa;
  o.repo = OSA_BUILD_REPO;
  o.run_jobs = false;
  o.memory = false;
  {
    SipManager m(o);
    for(int mm = 4 * 60; mm <= 20 * 60 + 5; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
  CHECK(scen::fills(prod_root + "/cores/a/2026-12-11").empty());
  CHECK(!scen::fills(prod_root + "/cores/b/2026-12-11").empty());
  CHECK(count_type(prod_root + "/cores/a/2026-12-11/journal.jsonl", "refused", "reason", "prod_regime_guard:") >= 1);
  CHECK_EQ(count_type(prod_root + "/cores/a/2026-12-11/decisions.jsonl", "entry_guard_set"), 1);
  int pa = 0, pb = 0;
  for(const J &r : read_jsonl(prod_root + "/var/alerts.jsonl")) {
    if(r.value("key", "") == "prod_regime_guard:a:2026-12-11") pa++;
    if(r.value("key", "").find(":b:") != std::string::npos) pb++;
  }
  CHECK_EQ(pa, 1);
  CHECK_EQ(pb, 0);
  CHECK(fs::exists(prod_root + "/reports/report_2026-12-11.json"));
  GateStatus ga, gb;
  CHECK(read_gate(prod_root, "a", ga) && read_gate(prod_root, "b", gb));
  CHECK(ga.production && !gb.production);
  J rep;
  CHECK(read_json(prod_root + "/reports/report_2026-12-11.json", rep));
  CHECK_EQ(rep["prod_review"]["core"].get<std::string>(), std::string("a"));
  CHECK(!rep["prod_review"]["regime"]["match"].get<bool>());
  CHECK(rep["prod_review"]["refused"].size() >= 1);
}

// ---------------- A22 PROD candidates, AI vs rules ----------------

// The 10-day window 11/30..12/11; each core's days from 11/30 on, in order:
//   prod (any): +10 +10 +10 -10 -10 -10       -> win 50%, net 0
//   c1 (any):   +50 +50 +50 +50 -20 -20       -> win 66.7%, net 160, worst -20
//   c2 (any):   +10 +10 +10 +10 -30 -30       -> win 66.7%, net -20, worst -30   (same win % as c1, lower net)
//   c3 (any):   +5 +5 +5 +5 +5 -100           -> win 83.3%, net -75              (best win %, ranked first)
//   c4 (bear):  +100 x 6                      -> best record, but declares bear on a bull day: not eligible
//   c5 (any):   +100 +100                     -> only 2 traded days: ranked after the cores with 5 or more
// Ranked: c3, c1, c2, c5; c4 not ranked. Recommended: c1 (c3 has a negative net; c1 beats PROD's 50% / 0).
TEST(prod_candidate_ranking) {
  std::string d = osa_test::scratch("rp_cand");
  const std::vector<std::string> wd = {"2026-11-30", "2026-12-01", "2026-12-02", "2026-12-03", "2026-12-04", "2026-12-07"};
  auto fill = [&](const std::string &core, const std::vector<double> &v, const std::string &regime) {
    make_core(d, core, "sip_rules", J{{"regime", regime}});
    for(size_t k = 0; k < v.size(); k++) day(d, core, wd[k], v[k]);
  };
  fill("prod", {10, 10, 10, -10, -10, -10}, "any");
  fill("c1", {50, 50, 50, 50, -20, -20}, "any");
  fill("c2", {10, 10, 10, 10, -30, -30}, "any");
  fill("c3", {5, 5, 5, 5, 5, -100}, "any");
  fill("c4", {100, 100, 100, 100, 100, 100}, "bear");
  fill("c5", {100, 100}, "any");
  day(d, "prod", "2026-12-11", 0);   // the report day exists (flat)
  put(d + "/cores/registry.json", "{\"production\": \"prod\"}\n");
  Regime bull = regime_of(RegimeLabel::Bull);
  bull.day = "2026-12-14";
  put(d + "/regime/2026-12-14.json", bull.to_json().dump());   // the next trading day's regime
  J r = build_daily_report(ReportOptions{d, "", "2026-12-11", 0});
  const J &c = r["candidates"];
  CHECK_EQ(c["regime"].get<std::string>(), std::string("bull"));
  CHECK_EQ(c["regime_day"].get<std::string>(), std::string("2026-12-14"));
  std::vector<std::string> order;
  for(const J &x : c["ranked"]) order.push_back(x["core"].get<std::string>() + (x["rank"].is_null() ? "-" : ""));
  std::vector<std::string> want = {"c3", "c1", "c2", "c5", "c4-"};
  CHECK(order == want);
  CHECK(near(c["ranked"][1]["window"]["net"].get<double>(), 160));
  CHECK(near(c["ranked"][0]["window"]["win_pct"].get<double>(), 83.3));   // 5 / 6, one decimal in the report
  CHECK(!c["ranked"][4]["eligible"].get<bool>());
  CHECK(c["ranked"][4]["why"].get<std::string>().find("declares bear but the market is bull") != std::string::npos);
  CHECK_EQ(c["recommend"].get<std::string>(), std::string("c1"));
  CHECK(c["text"].get<std::string>().find("consider promoting c1") == 0);
  // the text section names the regime it ranked on
  CHECK(render_report_text(r).find("PROD candidates (regime bull for 2026-12-14") != std::string::npos);
}

// brain (ai_trader): 11/20 +100; 12/03 +30 - 10 AI = +20; 12/08 0 - 5 AI = -5; 12/10 +40 - 10 AI = +30
// r1 (sip_rules): 11/20 -50; 12/01 -10; 12/09 +20; 12/11 -40.   r2 (simple_rules): 12/10 +10
// Windows to 12/11: 5 = 12/07..12/11, 10 = 11/30..12/11, 20 = 11/13..12/11 (11/26 is a holiday).
//   AI    5: traded 2, green 1, 50%, net +25, worst -5, red weeks 0
//        10: 3, 2, 66.7%, +45;          20: 4, 3, 75%, +145
//   rules 5: r1 12/09 +20, 12/11 -40, r2 12/10 +10 -> 3 traded, 2 green, 66.7%, net -10, worst -40, red weeks 1
//         (r1's week of 12/07 = -20; r2's = +10)
//        10: + r1 12/01 -10 -> 4, 2, 50%, -20, red weeks 2 (r1 weeks 11/30 and 12/07)
//        20: + r1 11/20 -50 -> 5, 2, 40%, -70, red weeks 3
TEST(ai_vs_rules_windows) {
  std::string d = osa_test::scratch("rp_ai_rules");
  make_core(d, "brain", "ai_trader");
  make_core(d, "r1");
  make_core(d, "r2", "simple_rules");
  put(d + "/cores/registry.json", "{\"production\": \"r1\"}\n");
  day(d, "brain", "2026-11-20", 100);
  day(d, "brain", "2026-12-03", 30);
  ai_cost(d, "brain", "2026-12-03", {10});
  day(d, "brain", "2026-12-08", 0);
  ai_cost(d, "brain", "2026-12-08", {5});
  day(d, "brain", "2026-12-10", 40);
  ai_cost(d, "brain", "2026-12-10", {4, 6});
  day(d, "r1", "2026-11-20", -50);
  day(d, "r1", "2026-12-01", -10);
  day(d, "r1", "2026-12-09", 20);
  day(d, "r1", "2026-12-11", -40);
  day(d, "r2", "2026-12-10", 10);
  J r = build_daily_report(ReportOptions{d, "", "2026-12-11", 0});
  CHECK(r["cores"].contains("r2"));
  const J &w = r["ai_vs_rules"]["windows"];
  CHECK_EQ(w["5"]["from"].get<std::string>(), std::string("2026-12-07"));
  CHECK_EQ(w["20"]["from"].get<std::string>(), std::string("2026-11-13"));
  auto chk = [&](const char *n, const char *g, int traded, int green, double pct, double net, double worst, int rw) {
    const J &x = w[n][g];
    CHECK_EQ(x["traded"].get<int>(), traded);
    CHECK_EQ(x["green"].get<int>(), green);
    CHECK(near(x["win_pct"].get<double>(), std::round(pct * 10) / 10));
    CHECK(near(x["net"].get<double>(), net));
    CHECK(near(x["worst"].get<double>(), worst));
    CHECK_EQ(x["red_weeks"].get<int>(), rw);
  };
  chk("5", "ai", 2, 1, 50, 25, -5, 0);
  chk("10", "ai", 3, 2, 200.0 / 3, 45, -5, 0);
  chk("20", "ai", 4, 3, 75, 145, -5, 0);
  chk("5", "rules", 3, 2, 200.0 / 3, -10, -40, 1);
  chk("10", "rules", 4, 2, 50, -20, -40, 2);
  chk("20", "rules", 5, 2, 40, -70, -50, 3);
  CHECK_EQ(w["20"]["rules"]["worst_day"].get<std::string>(), std::string("r1 2026-11-20"));
  CHECK(w["10"]["ai"]["cores"].contains("brain"));
  std::string text = render_report_text(r);
  CHECK(text.find("AI vs rules") != std::string::npos);
}

TEST_MAIN()
