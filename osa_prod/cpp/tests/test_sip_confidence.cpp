// SPDX-License-Identifier: GPL-3.0-or-later
// test_sip_confidence.cpp: the SIP plan outcome store, the confidence model and the session scores
// (cpp/src/data/sip/sip_outcomes.h, sip_confidence.h; docs/sip_confidence.md).
#include <filesystem>
#include <fstream>

#include "sip_confidence.h"
#include "test_main.h"

using namespace osa;
using namespace osa::sipconf;
namespace fs = std::filesystem;

namespace {
void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path) << text;
}
OutcomeRecord rec(const std::string &day, const std::string &sym, double net, int targets, bool stopped, double score = 60,
                  const std::string &setup = "Scale in", const std::string &session = "regular", bool entered = true) {
  OutcomeRecord r;
  r.day = day;
  r.session = session;
  r.symbol = sym;
  r.score = score;
  r.band = score_band(score);
  r.setup = setup;
  r.entered = entered;
  r.stopped = stopped;
  r.targets_hit = targets;
  r.net_pct = entered ? net : NAN;
  r.net_dollars = entered ? net * 10000 : 0;
  r.r_mult = entered ? net * 10 : NAN;
  r.result = result_of(entered, stopped, targets);
  return r;
}
DayOutcomes day_of(const std::string &day, const std::vector<OutcomeRecord> &recs, const std::string &source = "osa") {
  DayOutcomes d;
  d.day = day;
  for(OutcomeRecord r : recs) {
    r.source = source;
    SessionReplay &s = d.sessions[r.session];
    s.phase = r.session;
    s.status = "final";
    s.source = source;
    s.picks++;
    s.records.push_back(r);
  }
  return d;
}
}  // namespace

// Hand-computed replay: buy 10 / add 9.50 / stop 9 / targets 11 12 13 14, 1000 shares (quarter 250).
// Bar 1 (low 9.90) fills the first leg, 500 at min(10, open 10.20) = 10. Bar 2 (high 11.20) sells 250 at 11.
// Bar 3 (high 12.10) sells 250 at 12: flat, "hit 2 of 4 targets". Net 2750 + 3000 - 5000 = +750 = +15% of cost;
// R = 0.15 x 10 / (10 - 9) = 1.5. The add (9.50) never filled.
TEST(simulate_hand_computed) {
  PlanLevels p;
  p.buy = 10;
  p.add = 9.5;
  p.stop = 9;
  p.targets = {11, 12, 13, 14};
  std::vector<SimBar> bars = {{0, 10.2, 10.3, 9.9, 10.0}, {60, 10.0, 11.2, 9.8, 11.0}, {120, 11.0, 12.1, 10.9, 12.0}};
  SimResult s = simulate(p, bars, 1000);
  CHECK(s.entered);
  CHECK(!s.stopped);
  CHECK_EQ(s.filled, 500);
  CHECK_EQ(s.targets_hit, 2);
  CHECK_EQ(s.net_dollars, 750.0);
  CHECK_EQ(s.net_pct, 0.15);
  CHECK_EQ(s.exit_reason, std::string("hit 2 of 4 targets"));
  CHECK_EQ(result_of(s.entered, s.stopped, s.targets_hit), std::string("target"));
  CHECK_EQ(round_n(r_multiple(s.net_pct, s.avg_entry, p.stop), 4), 1.5);
  CHECK_EQ(classify(s).first, std::string("Win"));
}

// A437: the one-entry plan: all 1000 at 10, no add though the archived row has one; 250 sold at 11 and at 12, the rest
// at the close 12: 2750 + 3000 + 6000 - 10000 = +1750
TEST(a437_one_entry_plan_buys_everything_at_the_start) {
  PlanLevels p;
  p.buy = 10;
  p.add = 9.5;
  p.stop = 9;
  p.targets = {11, 12, 13, 14};
  p.one_entry = true;
  SimResult s = simulate(p, {{0, 10.2, 10.3, 9.4, 10.0}, {60, 10.0, 11.2, 9.8, 11.0}, {120, 11.0, 12.1, 10.9, 12.0}}, 1000);
  CHECK_EQ(s.filled, 1000);
  CHECK_EQ(s.avg_entry, 10.0);
  CHECK_EQ(s.net_dollars, 1750.0);
}

// A bar touching the stop and a target counts as the stop (the old OSA's pessimistic rule); no fill: no entry
TEST(simulate_stop_first_and_no_entry) {
  PlanLevels p;
  p.buy = 10;
  p.stop = 9;
  p.targets = {11};
  SimResult s = simulate(p, {{0, 10, 11.5, 8.5, 9}}, 1000);
  CHECK(s.stopped);
  CHECK_EQ(s.targets_hit, 0);
  CHECK_EQ(s.net_dollars, -500.0);   // 500 at 10, out at min(9, open 10) = 9
  CHECK_EQ(result_of(s.entered, s.stopped, s.targets_hit), std::string("stop"));
  CHECK_EQ(classify(s).first, std::string("Loss (stopped)"));
  SimResult n = simulate(p, {{0, 10.5, 10.8, 10.2, 10.6}}, 1000);
  CHECK(!n.entered);
  CHECK_EQ(classify(n).first, std::string("No entry"));
  CHECK_EQ(result_of(n.entered, n.stopped, n.targets_hit), std::string("no_entry"));
}

// the old OSA's confidence level on its 2026-12-14 numbers: win 0.5469 -> 55 x 0.9115 = 50.13; expectancy 0.0157 ->
// 30 (capped); top band 0.6786 > bottom band 0.5185 -> 15. 95.1, High, 309 trades.
TEST(confidence_level_matches_old_osa) {
  Stats o;
  o.taken = 309;
  o.wins = 169;
  o.win_rate = 0.5469;
  o.expectancy = 0.0157;
  Stats lo, hi;
  lo.win_rate = 0.5185;
  hi.win_rate = 0.6786;
  Level l = confidence_level(o, {{"0-40", lo}, {"70+", hi}});
  CHECK_EQ(l.score, 95.1);
  CHECK_EQ(l.label, std::string("High"));
  CHECK(!l.provisional);
  CHECK_EQ(l.basis, std::string("169 wins in 309 trades"));
  // inverted calibration: 5 instead of 15; 10 trades: provisional, scaled by 10/20
  Stats few = o;
  few.taken = 10;
  few.wins = 5;
  Level p = confidence_level(few, {{"0-40", hi}, {"70+", lo}});
  CHECK_EQ(p.score, round_n((50.1325 + 30 + 5) * 0.5, 1));
  CHECK(p.provisional);
  CHECK_EQ(p.label, std::string("Low (provisional)"));   // 42.6: under 45
  Level none = confidence_level(Stats(), {});
  CHECK_EQ(none.label, std::string("No data"));
  CHECK_EQ(none.score, 0.0);
}

// The model on a fixture: 24 regular records (16 wins of +3%, 8 stops of -2%) and a pick per bucket
TEST(model_on_fixture) {
  std::vector<OutcomeRecord> v;
  for(int i = 0; i < 16; i++) v.push_back(rec("2026-12-1" + std::to_string(i % 4), "W" + std::to_string(i), 0.03, 1, false, 72, "Full size"));
  for(int i = 0; i < 8; i++) v.push_back(rec("2026-12-1" + std::to_string(i % 4), "L" + std::to_string(i), -0.02, 0, true, 45, "Scale in"));
  v.push_back(rec("2026-12-10", "N0", 0, 0, false, 45, "Scale in", "regular", false));   // no entry: a pick, not a trade
  std::vector<DayOutcomes> seed;
  for(int d = 0; d < 4; d++) {
    std::vector<OutcomeRecord> dr;
    for(auto &r : v) if(r.day == "2026-12-1" + std::to_string(d)) dr.push_back(r);
    seed.push_back(day_of("2026-12-1" + std::to_string(d), dr, "old_osa"));
  }
  Pool pool = build_pool({}, seed);
  CHECK_EQ(pool.source, std::string("seed"));
  std::vector<PickIn> picks = {{"regular", "AAA", "Full size", 1, 75}, {"regular", "BBB", "Hold off", 2, 50}};
  ConfOptions o;
  J m = build_confidence(pool, picks, {}, o);
  CHECK_EQ(m["overall"]["picks"].get<int>(), 25);
  CHECK_EQ(m["overall"]["taken"].get<int>(), 24);
  CHECK_EQ(m["overall"]["wins"].get<int>(), 16);
  CHECK_EQ(m["overall"]["win_rate"].get<double>(), 0.6667);
  CHECK_EQ(m["overall"]["expectancy"].get<double>(), 0.0133);
  CHECK_EQ(m["overall"]["target_rate"].get<double>(), 0.6667);
  CHECK_EQ(m["overall"]["stop_rate"].get<double>(), 0.3333);
  // 55 (win >= 60%) + 30 x 0.0133/0.015 = 26.6 + 15 (70+ wins 100% > 40-55 wins 0%) = 96.6
  CHECK_EQ(m["confidence"]["score"].get<double>(), 96.6);
  CHECK_EQ(m["calibration"].size(), 2u);
  CHECK_EQ(m["days"].get<int>(), 4);
  // AAA: Full size | 70+ has 16 trades (< 20): band 70+ also 16, setup Full size 16 -> "all" (24 >= 20), firm
  CHECK_EQ(m["picks"][0]["bucket"].get<std::string>(), std::string("all"));
  CHECK(!m["picks"][0]["min_sample"].get<bool>());
  // the bucket stats carry the minimum-sample flag
  bool seen = false;
  for(const J &b : m["buckets"])
    if(b["bucket"] == "Full size|70+") {
      seen = true;
      CHECK(b["min_sample"].get<bool>());
      CHECK_EQ(b["taken"].get<int>(), 16);
      CHECK_EQ(b["win_rate"].get<double>(), 1.0);
      CHECK_EQ(b["avg_r"].get<double>(), 0.3);
    }
  CHECK(seen);
  // with a minimum of 10 the pick finds its own setup x band bucket: 100% wins, +3%, 100% Target 1 -> 100
  o.min_samples = 10;
  J m2 = build_confidence(pool, picks, {}, o);
  CHECK_EQ(m2["picks"][0]["bucket"].get<std::string>(), std::string("Full size|70+"));
  CHECK_EQ(m2["picks"][0]["confidence"].get<double>(), 100.0);
  CHECK_EQ(m2["picks"][0]["label"].get<std::string>(), std::string("High"));
}

// Too few results anywhere: the pick's confidence is scaled by sample / minimum and flagged
TEST(min_sample_flag) {
  std::vector<OutcomeRecord> v;
  for(int i = 0; i < 5; i++) v.push_back(rec("2026-12-11", "W" + std::to_string(i), 0.03, 1, false, 60));
  Pool pool = build_pool({day_of("2026-12-11", v)}, {}, 100);
  J m = build_confidence(pool, {{"regular", "AAA", "Scale in", 1, 60}}, {}, ConfOptions());
  const J &p = m["picks"][0];
  CHECK(p["min_sample"].get<bool>());
  CHECK_EQ(p["bucket"].get<std::string>(), std::string("all"));
  CHECK_EQ(p["sample"].get<int>(), 5);
  CHECK_EQ(p["confidence"].get<double>(), 25.0);   // 100 x 5 / 20
  CHECK_EQ(p["label"].get<std::string>(), std::string("Low (provisional)"));
  CHECK(m["confidence"]["provisional"].get<bool>());
  CHECK(m["overall"]["min_sample"].get<bool>());
}

// Seed, then own: own replaces the seed's record of the same day / session / symbol; from own_min on, own only
TEST(seed_then_own_switch) {
  std::vector<DayOutcomes> seed = {day_of("2026-12-10", {rec("2026-12-10", "AAA", -0.05, 0, true), rec("2026-12-10", "BBB", 0.02, 1, false)}, "old_osa")};
  std::vector<DayOutcomes> own = {day_of("2026-12-10", {rec("2026-12-10", "AAA", 0.04, 2, false)})};
  Pool p = build_pool(own, seed, 2);
  CHECK_EQ(p.source, std::string("seed+osa"));
  CHECK_EQ(p.own_taken, 1);
  CHECK_EQ(p.records.size(), 2u);
  for(const OutcomeRecord &r : p.records)
    if(r.symbol == "AAA") { CHECK_EQ(r.source, std::string("osa")); CHECK_EQ(r.net_pct, 0.04); }
  own.push_back(day_of("2026-12-11", {rec("2026-12-11", "CCC", 0.01, 0, false)}));
  Pool q = build_pool(own, seed, 2);
  CHECK_EQ(q.source, std::string("osa"));
  CHECK_EQ(q.records.size(), 2u);
  for(const OutcomeRecord &r : q.records) CHECK_EQ(r.source, std::string("osa"));
  // a live (not final) own session is not a result yet
  own[1].sessions["regular"].status = "live";
  CHECK_EQ(build_pool(own, seed, 2).source, std::string("seed+osa"));
  CHECK_EQ(build_pool({}, seed, 2).source, std::string("seed"));
}

// The file contract: the names and the old OSA's keys the pages and readers use
TEST(file_contract_keys) {
  std::string root = osa_test::scratch("conf_files");
  std::vector<OutcomeRecord> v;
  for(int i = 0; i < 3; i++) v.push_back(rec("2026-12-11", "S" + std::to_string(i), 0.01 * (i - 1), i, i == 0, 50));
  v.push_back(rec("2026-12-11", "P0", 0.02, 1, false, 40, "Scale in", "pre"));
  std::vector<DayOutcomes> own = {day_of("2026-12-11", v)};
  J m = build_confidence(build_pool(own, {}), {{"regular", "S0", "Scale in", 1, 50}}, {{"Scale in", 0.5, 10}}, ConfOptions());
  auto files = write_confidence_files(root, m, "2026-12-11 16:35:00");
  CHECK_EQ(files.size(), 3u);
  J j;
  CHECK(read_json(root + "/screeners/sip/validation/sip_confidence.json", j));
  for(const char *k : {"overall", "confidence", "calibration", "patterns", "plans", "days", "first_day", "last_day", "records",
                       "schema", "source", "own_taken", "own_min", "min_samples", "buckets", "picks", "trader_check"})
    CHECK(j.contains(k));
  for(const char *k : {"score", "label", "sample", "provisional", "basis"}) CHECK(j["confidence"].contains(k));
  for(const char *k : {"picks", "taken", "wins", "win_rate", "avg_win", "avg_loss", "expectancy", "avg_dollars", "avg_r", "target_rate",
                       "stop_rate", "flat_rate", "min_sample"})
    CHECK(j["overall"].contains(k));
  for(const char *k : {"collapse_risk", "warning", "session", "earnings", "setup"}) CHECK(j["patterns"].contains(k));
  for(const char *k : {"session", "rank", "symbol", "setup", "score", "band", "confidence", "label", "bucket", "sample", "min_sample"})
    CHECK(j["picks"][0].contains(k));
  CHECK_EQ(j["records"].get<int>(), 3);   // the regular session only (the old OSA's record set)
  CHECK_EQ(j["trader_check"][0]["trades"].get<int>(), 1);
  std::string html;
  CHECK(read_text(root + "/screeners/sip/validation/sip_confidence.inc.html", html));
  CHECK(html.find("osa-ring") != std::string::npos);
  CHECK(html.find("<span>confidence</span>") != std::string::npos);
  CHECK(html.find("learn") == std::string::npos);
  CHECK(html.find("Scale-in") == std::string::npos);   // no scaling in (D20) in the plans text
  CHECK_EQ(j["schema"].get<std::string>(), std::string("sip_confidence/2"));
  J store = build_session_scores(own, {}, "2026-12-11 16:12");
  CHECK_EQ(write_session_score_files(root, store, "2026-12-11 16:12:00").size(), 4u);
  J s;
  CHECK(read_json(root + "/screeners/sip/validation/sip_session_scores.json", s));
  for(const char *k : {"days", "updated", "shares", "averages"}) CHECK(s.contains(k));
  const J &d = s["days"]["2026-12-11"];
  for(const char *k : {"day", "sessions", "combined", "updated"}) CHECK(d.contains(k));
  for(const char *k : {"phase", "label", "status", "list_time", "updated", "trades", "missing", "picks", "taken", "wins", "win_rate",
                       "avg_result", "net_dollars", "score", "final"})
    CHECK(d["sessions"]["regular"].contains(k));
  for(const char *k : {"Rank", "Ticker", "Outcome", "Why", "Entered", "Net_Pct", "Net_Dollars", "Targets_Hit", "Stopped", "Result", "R"})
    CHECK(d["sessions"]["regular"]["trades"][0].contains(k));
  CHECK_EQ(d["combined"]["picks"].get<int>(), 4);
  CHECK(d["combined"].contains("sessions_scored"));
  for(const char *k : {"night", "pre", "regular", "post", "day"}) CHECK(s["averages"].contains(k));
  std::string pub;
  CHECK(read_text(root + "/screeners/sip/validation/sip_session_scores_public.inc.html", pub));
  CHECK(pub.find(" sh</dt>") == std::string::npos);
  fs::remove_all(root);
}

// The session score (the old OSA's formula): 2 trades, 1 win of +3%, 1 loss of -1%, both reached Target 1:
// 55 x min(0.5/0.6, 1) = 45.83 + 30 x min(0.01/0.015, 1) = 20 + 15 x 1 = 15 -> 80.8
TEST(session_score_formula) {
  OutcomeRecord a = rec("2026-12-11", "A", 0.03, 1, false), b = rec("2026-12-11", "B", -0.01, 1, true);
  CHECK_EQ(*trade_score({&a, &b}), 80.8);
  OutcomeRecord n = rec("2026-12-11", "N", 0, 0, false, 50, "Scale in", "regular", false);
  CHECK(!trade_score({&n}).has_value());
}

// The lists and the replay of a day: the pre-open list (last at or before 09:30), the first pre-market list, bars from a
// fixture folder; a live session uses closed bars only and a final session is never replayed again
TEST(replay_day_from_archive) {
  std::string root = osa_test::scratch("conf_replay"), fx = root + "/fx";
  std::string head = "DT_Rank,Session_Day,Ticker,Day_Trade_Score,Sessions,Collapse_Risk,Entry_Style,Buy_Start,Add_Price,Stop_Exit,"
                     "Sell_Target_1,Sell_Target_2,Sell_Target_3,Sell_Target_4,Warnings,Earnings_Timing\n";
  std::string hist = root + "/screeners/sip/reports/archive/history/";
  put(hist + "sip_daytrade_top10_20261211_092504.csv", head + "1,2026-12-11,AAA,72,Pre-market,Low,Full size,10,9.5,9,11,12,13,14,,\n");
  put(hist + "sip_daytrade_top10_20261211_094000.csv", head + "1,2026-12-11,ZZZ,99,,Low,Full size,10,9.5,9,11,12,13,14,,\n");
  put(hist + "sip_daytrade_top10_pre_20261211_070001.csv", head + "1,2026-12-11,AAA,40,,High,Scale in,10,9.5,9,11,12,13,14,a; b,\n");
  // 2026-12-11 is EST (UTC-5): 09:31 ET = 14:31Z; pre-market 07:10 ET = 12:10Z
  put(fx + "/bars/AAA.json", R"([{"t":"2026-12-11T12:10:00Z","o":10.1,"h":10.2,"l":9.95,"c":10.0,"v":100},
      {"t":"2026-12-11T14:31:00Z","o":10.2,"h":10.3,"l":9.9,"c":10.0,"v":100},
      {"t":"2026-12-11T14:32:00Z","o":10.0,"h":11.2,"l":9.8,"c":11.0,"v":100},
      {"t":"2026-12-11T15:30:00Z","o":11.0,"h":12.1,"l":10.9,"c":12.0,"v":100}])");
  FixtureSource src(fx);
  cal::Date day{2026, 12, 11};
  SessionList l = find_session_list(root, day, "regular");
  CHECK(l.have);
  CHECK_EQ(str(l.rows[0], "Ticker"), std::string("AAA"));   // not the 09:40 list (hindsight)
  SessionList pre = find_session_list(root, day, "pre");
  CHECK(pre.have);
  CHECK_EQ(pre.list_time, std::string("07:00"));
  // 09:40 ET: regular live with the two closed bars (09:31, 09:32), pre final, post waiting
  Ts mid = cal::from_et(day, 580);
  DayOutcomes d = replay_day(root, src, day, mid, DayOutcomes());
  CHECK_EQ(d.sessions["regular"].status, std::string("live"));
  CHECK_EQ(d.sessions["regular"].records.size(), 1u);
  CHECK_EQ(d.sessions["regular"].records[0].targets_hit, 1);
  CHECK(d.sessions["regular"].records[0].why.find("open, marked") != std::string::npos);
  CHECK_EQ(d.sessions["pre"].status, std::string("final"));
  CHECK_EQ(d.sessions["pre"].records[0].setup, std::string("Scale in"));
  CHECK_EQ(d.sessions["pre"].records[0].warnings, 2);
  CHECK_EQ(d.sessions["post"].status, std::string("waiting"));
  CHECK_EQ(d.sessions["night"].status, std::string("no list"));
  // after the close: regular final, the 10:30 bar hits Target 2 (the Win of the hand-computed test)
  Ts eod = cal::from_et(day, 21 * 60);
  DayOutcomes e = replay_day(root, src, day, eod, d);
  const OutcomeRecord &r = e.sessions["regular"].records[0];
  CHECK_EQ(e.sessions["regular"].status, std::string("final"));
  CHECK_EQ(r.result, std::string("target"));
  CHECK_EQ(r.targets_hit, 2);
  CHECK_EQ(r.net_pct, 0.15);
  CHECK_EQ(r.setup, std::string("Full size"));
  CHECK_EQ(r.band, std::string("70+"));
  CHECK_EQ(e.sessions["post"].status, std::string("no list"));
  // stored and read back; a final session is frozen (a changed archive does not change it)
  CHECK(write_day(root + "/out", e));
  DayOutcomes back;
  CHECK(read_day(root + "/out", "2026-12-11", back));
  CHECK_EQ(back.sessions["regular"].records[0].net_pct, 0.15);
  fs::remove(hist + "sip_daytrade_top10_20261211_092504.csv");
  DayOutcomes again = replay_day(root, src, day, eod + 3600, back);
  CHECK_EQ(again.sessions["regular"].records.size(), 1u);
  fs::remove_all(root);
}

// The seed from the old OSA's files (read only): learning.jsonl joined with the pre-open list and the validation CSV,
// and the session scores' other sessions
TEST(seed_from_old_osa_files) {
  std::string osa = osa_test::scratch("conf_seed"), out = osa + "_out";
  std::string head = "DT_Rank,Session_Day,Ticker,Day_Trade_Score,Entry_Style,Buy_Start,Stop_Exit\n";
  put(osa + "/screeners/sip/reports/archive/history/sip_daytrade_top10_20261211_092000.csv", head + "1,2026-12-11,AAA,62,Scale in,10,9\n");
  put(osa + "/screeners/sip/validation/learning.jsonl",
      R"({"session_day": "2026-12-11", "ticker": "AAA", "rank": 1, "features": {"Collapse_Risk": "Low", "Warning_Count": 0, "Earnings_Timing": NaN, "Sessions": "Pre-market"}, "outcome": "Win", "net_pct": 0.05, "net_dollars": 500.0, "targets_hit": 1, "stopped": false, "entered": true, "why": "x", "predicted_score": 62.0, "shares": 1000})"
      "\n");
  put(osa + "/screeners/sip/validation/sip_validation_2026-12-11.csv", "DT_Rank,Ticker,Average_Entry,Stop_Exit\n1,AAA,10,9\n");
  put(osa + "/screeners/sip/validation/sip_session_scores.json",
      R"J({"days": {"2026-12-11": {"day": "2026-12-11", "sessions": {
        "pre": {"status": "final", "list_time": "07:00", "picks": 2, "missing": [], "trades": [{"Rank": 1, "Ticker": "BBB", "Outcome": "Loss (stopped)", "Why": "y", "Entered": true, "Net_Pct": -0.04, "Net_Dollars": -400.0, "Targets_Hit": 0, "Stopped": true}]},
        "regular": {"status": "final", "list_time": "09:30", "picks": 3, "missing": ["CCC"], "trades": []},
        "post": {"status": "live", "picks": 1, "trades": []}}}}})J");
  SeedReport rep = seed_from_old_osa(osa, out);
  CHECK_EQ(rep.learning, 1);
  CHECK_EQ(rep.with_setup, 1);
  CHECK_EQ(rep.with_entry, 1);
  CHECK_EQ(rep.session_trades, 1);
  DayOutcomes d;
  CHECK(read_day(out, "2026-12-11", d));
  const OutcomeRecord &r = d.sessions["regular"].records[0];
  CHECK_EQ(r.setup, std::string("Scale in"));
  CHECK_EQ(r.band, std::string("55-70"));
  CHECK_EQ(r.source, std::string("old_osa"));
  CHECK_EQ(round_n(r.r_mult, 4), 0.5);   // 0.05 x 10 / (10 - 9)
  CHECK(!r.earnings);                    // NaN in learning.jsonl is "no earnings"
  CHECK_EQ(d.sessions["regular"].picks, 3);       // the session scores' pick count (the missing pick included)
  CHECK_EQ(d.sessions["pre"].records[0].result, std::string("stop"));
  CHECK(!d.sessions.count("post"));               // a live session is not seeded
  fs::remove_all(osa);
  fs::remove_all(out);
}

TEST_MAIN()
