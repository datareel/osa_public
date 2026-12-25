// SPDX-License-Identifier: GPL-3.0-or-later
// Level 2 for trading (docs/level2.md): the check of each level2_mode, the session's decisions and refusals, the
// reader of the depth job's file (newest at or before, stale, never the future), the recorded source a restart
// answers from, the AI context section, and the settings.
#include <fstream>

#include "level2_book.h"
#include "level2_context.h"
#include "scenario.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static OrderIntent entry(const std::string &s, Side side, double price, Qty q, double stop) {
  OrderIntent o;
  o.symbol = s;
  o.side = side;
  o.type = OrderType::Limit;
  o.limit = px(price);
  o.qty = q;
  o.purpose = Purpose::Entry;
  o.risk_stop = px(stop);
  return o;
}

static BookRead book(double ratio, const std::string &full) {
  BookRead b;
  b.known = true;
  b.t = scen::at(10, 0);
  b.ratio = ratio;
  b.full_book = full;
  b.imbalance = "balanced";
  b.spread = "normal";
  b.spread_pct = 0.3;
  return b;
}

static BookRead none(const std::string &why = "no book read") {
  BookRead b;
  b.why = why;
  return b;
}

static CoreConfig cfg(const std::string &mode) {
  CoreConfig c;
  c.name = "t";
  c.trade.max_position_dollars = 5000;
  c.trade.max_risk_per_trade = 100;
  c.trade.max_daily_loss = 300;
  c.trade.max_total_exposure = 100000;
  c.trade.max_open_positions = 20;
  c.trade.max_trades_per_day = 0;
  c.trade.level2_mode = mode;
  return c;
}

TEST(level2_check_modes) {
  TradeSettings t;
  CHECK_EQ(t.level2_mode, std::string("shadow"));   // the default: logged only
  CHECK_EQ(t.level2_max_age_sec, 120);
  CHECK(t.level2_min_bid_ask_ratio == 2.0);
  // shadow / enforce: the old OSA's book_gate (a buy refused when sellers lead; a short when buyers lead)
  for(const char *m : {"shadow", "enforce"}) {
    t.level2_mode = m;
    CHECK(!level2_check(t, Side::Buy, book(0.7, "sellers_lead")).empty());
    CHECK(!level2_check(t, Side::Buy, book(0.4, "sellers_strong")).empty());
    CHECK(level2_check(t, Side::Buy, book(1.0, "balanced")).empty());
    CHECK(level2_check(t, Side::Buy, book(2.5, "buyers_strong")).empty());
    CHECK(!level2_check(t, Side::Short, book(1.4, "buyers_lead")).empty());
    CHECK(level2_check(t, Side::Short, book(0.4, "sellers_strong")).empty());
    CHECK(level2_check(t, Side::Buy, none()).empty());   // no fresh book: trades as without one
  }
  CHECK_EQ(level2_check(t, Side::Buy, book(0.7, "sellers_lead")), std::string("sellers lead the book (sellers_lead, bid / ask ratio 0.70)"));
  t.level2_mode = "require_buyers_strong";
  CHECK(level2_check(t, Side::Buy, book(2.0, "buyers_strong")).empty());
  CHECK(level2_check(t, Side::Buy, book(3.1, "buyers_strong")).empty());
  CHECK_EQ(level2_check(t, Side::Buy, book(1.9, "buyers_lead")), std::string("bid / ask ratio 1.90 under 2.00"));
  CHECK_EQ(level2_check(t, Side::Buy, none("stale: 300 s old")), std::string("no fresh book (stale: 300 s old)"));
  CHECK(!level2_check(t, Side::Buy, book(0, "unknown")).empty());
  CHECK(level2_check(t, Side::Short, book(0.5, "sellers_strong")).empty());
  CHECK(!level2_check(t, Side::Short, book(0.6, "sellers_lead")).empty());
  t.level2_min_bid_ask_ratio = 1.5;
  CHECK(level2_check(t, Side::Buy, book(1.6, "buyers_lead")).empty());
  t.level2_mode = "off";
  CHECK(level2_check(t, Side::Buy, none()).empty());
  CHECK(level2_check(t, Side::Buy, book(0.1, "sellers_strong")).empty());
}

static std::vector<J> decisions(const std::string &out, const std::string &type) {
  std::vector<J> v;
  for(const J &d : read_jsonl(out + "/decisions.jsonl"))
    if(d.value("type", "") == type) v.push_back(d);
  return v;
}

TEST(level2_session_shadow_enforce_require) {
  FixedLevel2Source src;
  src.m_["SELL"] = book(0.6, "sellers_lead");
  src.m_["BUYS"] = book(2.4, "buyers_strong");
  src.m_["EVEN"] = book(1.1, "balanced");
  Ts now = scen::at(10, 1);
  {   // shadow: every entry goes on; the would-be refusal and the missing book are decisions
    std::string out = osa_test::scratch("l2_shadow");
    Session s(cfg("shadow"), out, scen::day());
    s.set_level2(&src);
    CHECK(s.submit(entry("SELL", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(s.submit(entry("NONE", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(s.submit(entry("BUYS", Side::Buy, 10, 10, 9.5), now).ok);
    std::vector<J> d = decisions(out, "level2");
    CHECK_EQ(d.size(), size_t(3));
    CHECK_EQ(d[0].value("filter", ""), std::string("shadow_would_refuse"));
    CHECK_EQ(d[0]["book"].value("full_book", ""), std::string("sellers_lead"));
    CHECK_EQ(d[1].value("filter", ""), std::string("no_level2"));
    CHECK_EQ(d[2].value("filter", ""), std::string("pass"));
    CHECK_EQ(decisions(out, "level2_at_entry").size(), size_t(3));   // the book at each entry placed
    CHECK(!s.submit(entry("SELL", Side::Buy, 10, 10, 9.5), now + 60).ok);   // one entry per position: SELL has a working entry
    CHECK_EQ(decisions(out, "level2").size(), size_t(3));   // once a symbol and verdict
  }
  {   // enforce: the sellers-led buy is refused; no book trades
    std::string out = osa_test::scratch("l2_enforce");
    Session s(cfg("enforce"), out, scen::day());
    s.set_level2(&src);
    SubmitResult r = s.submit(entry("SELL", Side::Buy, 10, 10, 9.5), now);
    CHECK(!r.ok);
    CHECK(r.reason.rfind("level2: sellers lead the book", 0) == 0);
    CHECK(s.submit(entry("NONE", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(s.submit(entry("EVEN", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK_EQ(decisions(out, "level2_at_entry").size(), size_t(2));   // not for the refused one
  }
  {   // require_buyers_strong: only the buyers-strong book buys; no book, no buy
    std::string out = osa_test::scratch("l2_require");
    Session s(cfg("require_buyers_strong"), out, scen::day());
    s.set_level2(&src);
    CHECK(s.submit(entry("BUYS", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(!s.submit(entry("EVEN", Side::Buy, 10, 10, 9.5), now).ok);
    SubmitResult r = s.submit(entry("NONE", Side::Buy, 10, 10, 9.5), now);
    CHECK(!r.ok);
    CHECK_EQ(r.reason, std::string("level2: no fresh book (no book read)"));
  }
  {   // 12/24: the refusal for no fresh book asks for the book (the wanted list); a refusal on a book that was read
      // (EVEN) and a shadow core's missing book do not
    struct Wants : FixedLevel2Source {
      std::vector<std::string> asked;
      void want(const std::string &sym, Ts) override { asked.push_back(sym); }
    } w;
    w.m_ = src.m_;
    std::string out = osa_test::scratch("l2_wanted");
    Session s(cfg("require_buyers_strong"), out, scen::day());
    s.set_level2(&w);
    CHECK(!s.submit(entry("EVEN", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(!s.submit(entry("XRX", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(w.asked == std::vector<std::string>({"XRX"}));
    Session sh(cfg("shadow"), osa_test::scratch("l2_wanted_shadow"), scen::day());
    sh.set_level2(&w);
    CHECK(sh.submit(entry("RGP", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK_EQ(w.asked.size(), size_t(1));
  }
  {   // off: nothing read, nothing written
    std::string out = osa_test::scratch("l2_off");
    Session s(cfg("off"), out, scen::day());
    s.set_level2(&src);
    CHECK(s.submit(entry("SELL", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(decisions(out, "level2").empty());
    CHECK(decisions(out, "level2_at_entry").empty());
  }
  {   // an AI core: never a rule, the book still recorded at its entries
    std::string out = osa_test::scratch("l2_ai");
    CoreConfig c = cfg("require_buyers_strong");
    c.model = ModelType::AiTrader;
    Session s(c, out, scen::day());
    s.set_level2(&src);
    CHECK(s.submit(entry("NONE", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(s.submit(entry("SELL", Side::Buy, 10, 10, 9.5), now).ok);
    CHECK(decisions(out, "level2").empty());
    CHECK_EQ(decisions(out, "level2_at_entry").size(), size_t(2));
  }
  {   // no source (a recorded day): as before
    std::string out = osa_test::scratch("l2_nosrc");
    Session s(cfg("require_buyers_strong"), out, scen::day());
    CHECK(s.submit(entry("NONE", Side::Buy, 10, 10, 9.5), now).ok);
  }
}

static void line(const std::string &p, Ts t, const std::string &sym, double ratio, const std::string &full, const std::string &bk = "level2") {
  fs::create_directories(fs::path(p).parent_path());
  std::ofstream(p, std::ios::app) << J{{"t", t}, {"time", cal::et_iso(t).substr(0, 19)}, {"symbol", sym}, {"book", bk}, {"ratio", ratio},
                                       {"near_ratio", 1.2}, {"spread_pct", 0.25}, {"full_book", full}, {"imbalance", "balanced"},
                                       {"spread", "normal"}, {"wall_above", false}, {"wall_below", true}}
                                          .dump()
                                   << "\n";
}

TEST(level2_file_newest_stale_never_future) {
  std::string root = osa_test::scratch("l2_file");
  std::string p = level2_day_path(root, scen::day());
  CHECK(p.find("/var/level2/") != std::string::npos);
  line(p, scen::at(10, 0), "ABC", 0.6, "sellers_lead");
  line(p, scen::at(10, 1), "ABC", 2.2, "buyers_strong");
  line(p, scen::at(10, 3), "ABC", 0.4, "sellers_strong");
  line(p, scen::at(10, 1), "ONE", 3.0, "buyers_strong", "level1");
  Level2File f(p);
  BookRead b = f.latest("ABC", scen::at(10, 2), 120);
  CHECK(b.known);
  CHECK(b.ratio == 2.2);   // the newest at or before 10:02, never the 10:03 read
  CHECK_EQ(b.age_sec, 60);
  CHECK(b.wall_below);
  CHECK(!f.latest("ABC", scen::at(9, 59), 120).known);           // nothing yet
  BookRead old = f.latest("ABC", scen::at(10, 10), 120);         // 7 min after the last read
  CHECK(!old.known);
  CHECK_EQ(old.why, std::string("stale: 420 s old"));
  CHECK(!f.latest("ONE", scen::at(10, 2), 120).known);           // a level 1 read is no book
  CHECK(!f.latest("ZZZ", scen::at(10, 2), 120).known);
  line(p, scen::at(10, 9), "ABC", 1.0, "balanced");             // the file grows: read as it grows
  CHECK(f.latest("ABC", scen::at(10, 10), 120).known);
}

TEST(level2_recorded_source_answers_a_restart_the_same) {
  std::string root = osa_test::scratch("l2_rec");
  std::string p = level2_day_path(root, scen::day()), inputs = root + "/inputs.jsonl";
  line(p, scen::at(10, 0), "ABC", 0.6, "sellers_lead");
  {
    FileLevel2Source s(root, scen::day(), inputs);
    CHECK(s.get("ABC", scen::at(10, 1), 120).known);
    CHECK(!s.get("XYZ", scen::at(10, 1), 120).known);
  }
  int recs = 0;
  for(const J &r : read_jsonl(inputs)) recs += r.value("type", "") == "level2";
  CHECK_EQ(recs, 2);
  fs::remove(p);   // the file gone or changed: the restart answers from inputs.jsonl
  line(p, scen::at(10, 0), "ABC", 3.0, "buyers_strong");
  FileLevel2Source again(root, scen::day(), inputs);
  BookRead b = again.get("ABC", scen::at(10, 1), 120);
  CHECK(b.known);
  CHECK(b.ratio == 0.6);
  CHECK_EQ(b.full_book, std::string("sellers_lead"));
  CHECK(!again.get("XYZ", scen::at(10, 1), 120).known);
  BookRead j = book_read_from_json(book_read_json(b));
  CHECK(j.known && j.ratio == b.ratio && j.full_book == b.full_book && j.age_sec == b.age_sec);
  CHECK(!book_read_from_json(book_read_json(none("stale: 9 s old"))).known);
  CHECK_EQ(book_read_from_json(book_read_json(none("stale: 9 s old"))).why, std::string("stale: 9 s old"));
}

TEST(level2_ai_context_section) {
  level2::publish("", 0);
  CHECK(level2::context_for({"ABC"}).contains("missing"));   // not published
  std::string root = osa_test::scratch("l2_ctx");
  cal::Date d = cal::to_et(scen::at(10, 0)).date;
  line(level2_day_path(root, d), scen::at(10, 0), "ABC", 2.5, "buyers_strong");
  level2::publish(root, scen::at(10, 1));
  J c = level2::context_for({"ABC", "XYZ"});
  CHECK(!c.contains("missing"));
  CHECK_EQ(c["symbols"]["ABC"].value("full_book", ""), std::string("buyers_strong"));
  CHECK(c["symbols"]["ABC"].value("ratio", 0.0) == 2.5);
  CHECK(c["symbols"]["XYZ"].contains("missing"));
  CHECK_EQ(c.value("max_age_sec", 0), 120);
  CHECK(level2::context_for({}).contains("missing"));
  level2::publish("", 0);
}

TEST(level2_settings_parse_and_refuse) {
  auto base = [] { return J{{"name", "t1"}, {"run_mode", "virtual"}, {"model", "sip_rules"}, {"settings", J::object()}}; };
  J j = base();
  j["settings"]["level2_mode"] = "require_buyers_strong";
  j["settings"]["level2_max_age_sec"] = 90;
  j["settings"]["level2_min_bid_ask_ratio"] = 2.5;
  CoreConfig c;
  std::vector<std::string> errors;
  CHECK(load_core_config(j, c, errors));
  CHECK_EQ(c.trade.level2_mode, std::string("require_buyers_strong"));
  CHECK_EQ(c.trade.level2_max_age_sec, 90);
  CHECK(c.trade.level2_min_bid_ask_ratio == 2.5);
  CoreConfig d;
  CHECK(load_core_config(base(), d, errors));
  CHECK_EQ(d.trade.level2_mode, std::string("shadow"));
  for(auto kv : std::vector<std::pair<std::string, J>>{{"level2_mode", J("on")}, {"level2_max_age_sec", J(5)}, {"level2_min_bid_ask_ratio", J(0.5)}}) {
    J k = base();
    k["settings"][kv.first] = kv.second;
    CoreConfig u;
    std::vector<std::string> e;
    CHECK(!load_core_config(k, u, e));
  }
}

TEST_MAIN()
