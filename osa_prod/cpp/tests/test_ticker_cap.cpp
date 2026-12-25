// SPDX-License-Identifier: GPL-3.0-or-later
// The per-ticker exposure cap across cores (ticker_cap.h, CHANGELOG A73): the settings file, the check, shadow (a
// decision and a count, the order unchanged), enforce (refused), AI cores never checked, the replay record, and two
// cores of one manager in the same ticker.
#include <fstream>

#include "scenario.h"
#include "sip_manager.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

OrderIntent buy(const std::string &s, double price, Qty q, double stop) {
  OrderIntent o;
  o.symbol = s;
  o.side = Side::Buy;
  o.type = OrderType::Limit;
  o.limit = px(price);
  o.qty = q;
  o.purpose = Purpose::Entry;
  o.risk_stop = px(stop);
  return o;
}

std::vector<J> cap_decisions(const std::string &folder) {
  std::vector<J> v;
  for(const J &r : read_jsonl(folder + "/decisions.jsonl"))
    if(r.value("type", "") == "ticker_cap") v.push_back(r);
  return v;
}

TickerHolders holders(double dollars_, std::vector<std::string> cores) {
  TickerHolders h;
  h.dollars = px(dollars_);
  h.cores = std::move(cores);
  return h;
}

}  // namespace

TEST(ticker_cap_settings_file) {
  TickerCapSettings s;
  std::vector<std::string> e;
  J repo;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/ticker_cap.json", repo));
  CHECK(load_ticker_cap(repo, s, e));
  CHECK(s.mode == TickerCapMode::Shadow);   // shadow by default: never changes an order
  CHECK(TickerCapSettings().mode == TickerCapMode::Shadow);
  CHECK(!load_ticker_cap(J{{"mode", "maybe"}}, s, e));
  CHECK(!load_ticker_cap(J{{"max_cores_per_ticker", -1}}, s, e));
  CHECK(!load_ticker_cap(J{{"max_dollars", 5}}, s, e));   // unknown key
  e.clear();
  CHECK(load_ticker_cap(J{{"mode", "enforce"}, {"max_cores_per_ticker", 1}, {"max_dollars_per_ticker", 0}}, s, e));
  CHECK(s.mode == TickerCapMode::Enforce);
  // the file: missing = the defaults; a bad one keeps the last good settings
  std::string d = osa_test::scratch("tc_file");
  TickerCapFile f(d + "/ticker_cap.json");
  TickerCapSettings got;
  got.mode = TickerCapMode::Enforce;
  CHECK(f.reload(got));
  CHECK(got.mode == TickerCapMode::Shadow);
  std::ofstream(d + "/ticker_cap.json") << R"({"mode": "off"})";
  CHECK(f.reload(got));
  CHECK(got.mode == TickerCapMode::Off);
  std::ofstream(d + "/ticker_cap.json") << R"({"mode": "loud"})";
  CHECK(!f.reload(got));
  CHECK(got.mode == TickerCapMode::Off);
  CHECK(!f.error().empty());
}

// The check: the others and this core; max_cores 2 refuses a third core; max_dollars 16,500 counts the others,
// what this core already has and this entry
TEST(ticker_cap_over_the_caps) {
  TickerCapSettings s;
  s.max_cores_per_ticker = 2;
  s.max_dollars_per_ticker = 16500;
  CHECK(ticker_cap_over(s, holders(0, {}), 0, px(8000)).empty());
  CHECK(ticker_cap_over(s, holders(8000, {"a"}), 0, px(8000)).empty());
  CHECK(!ticker_cap_over(s, holders(8000, {"a", "b"}), 0, px(100)).empty());   // a third core
  CHECK(!ticker_cap_over(s, holders(9000, {"a"}), 0, px(8000)).empty());        // 17,000 dollars
  CHECK(!ticker_cap_over(s, holders(4000, {"a"}), px(5000), px(8000)).empty()); // own 5,000 counts
  s.max_cores_per_ticker = 0;
  s.max_dollars_per_ticker = 0;
  CHECK(ticker_cap_over(s, holders(1e6, {"a", "b", "c"}), 0, px(8000)).empty());   // both caps off
  s.max_cores_per_ticker = 1;
  s.mode = TickerCapMode::Off;
  CHECK(ticker_cap_over(s, holders(1, {"a"}), 0, px(1)).empty());
}

// Shadow: the entry goes ahead unchanged, one ticker_cap decision per symbol (filter shadow_would_refuse), counted
// in the status. Enforce: refused "ticker_cap: ...", counted as refused.
TEST(ticker_cap_shadow_never_changes_an_order_enforce_refuses) {
  FixedTickerCap cap;
  cap.s.max_cores_per_ticker = 1;
  cap.m["XYZ"] = holders(5000, {"private_rules_simple"});
  {
    std::string out = osa_test::scratch("tc_shadow");
    Session s(scen::core("public_simple"), out, scen::day());
    s.set_ticker_cap(&cap);
    SubmitResult r = s.submit(buy("XYZ", 10, 500, 9.5), scen::at(10, 0));
    CHECK(r.ok);
    CHECK_EQ(s.open_orders("XYZ").size(), size_t(1));
    CHECK_EQ(s.open_orders("XYZ")[0]->in.qty, 500);   // unchanged
    std::vector<J> d = cap_decisions(out);
    CHECK_EQ(d.size(), size_t(1));
    if(!d.empty()) {
      CHECK_EQ(d[0].value("filter", ""), std::string("shadow_would_refuse"));
      CHECK_EQ(d[0].value("mode", ""), std::string("shadow"));
    }
    CHECK_EQ(s.ticker_cap_status()["shadow_would_refuse"].get<int>(), 1);
    CHECK_EQ(s.ticker_cap_status()["refused"].get<int>(), 0);
    // a ticker nobody else is in: no decision
    CHECK(s.submit(buy("FREE", 10, 100, 9.5), scen::at(10, 1)).ok);
    CHECK_EQ(cap_decisions(out).size(), size_t(1));
  }
  {
    cap.s.mode = TickerCapMode::Enforce;
    std::string out = osa_test::scratch("tc_enforce");
    Session s(scen::core("public_simple"), out, scen::day());
    s.set_ticker_cap(&cap);
    SubmitResult r = s.submit(buy("XYZ", 10, 500, 9.5), scen::at(10, 0));
    CHECK(!r.ok);
    CHECK(r.reason.rfind("ticker_cap: ", 0) == 0);
    CHECK(s.open_orders("XYZ").empty());
    CHECK_EQ(s.ticker_cap_status()["refused"].get<int>(), 1);
    // exits are never checked: a sale of shares not held is refused for its own reason, not the cap
    OrderIntent sell;
    sell.symbol = "XYZ";
    sell.side = Side::Sell;
    sell.type = OrderType::Market;
    sell.qty = 1;
    sell.purpose = Purpose::Exit;
    SubmitResult x = s.submit(sell, scen::at(10, 1));
    CHECK(x.reason.find("ticker_cap") == std::string::npos);
  }
}

// AI cores set their own risk (owner rule): even in enforce the cap never checks an AI core's entry
TEST(ticker_cap_never_checks_an_ai_core) {
  FixedTickerCap cap;
  cap.s.mode = TickerCapMode::Enforce;
  cap.s.max_cores_per_ticker = 1;
  cap.m["XYZ"] = holders(5000, {"public_simple"});
  std::string out = osa_test::scratch("tc_ai");
  CoreConfig c = scen::core("ai_trader");
  CHECK(is_ai_model(c.model));
  Session s(c, out, scen::day());
  s.set_ticker_cap(&cap);
  SubmitResult r = s.submit(buy("XYZ", 10, 100, 9.5), scen::at(10, 0));
  CHECK(r.ok);
  CHECK(cap_decisions(out).empty());
  CHECK(!s.ticker_cap_status()["checked"].get<bool>());
}

// A192: each group on its own: an AI core's holdings never count toward a rules core's cap, nor a rules core's
// toward an AI core's; a core with no group set is a rules core
TEST(ticker_cap_counts_only_the_same_group) {
  TickerExposure book;
  book.set("a", [](const std::string &s) { return s == "XYZ" ? px(4000) : 0; });
  book.set("tam", [](const std::string &s) { return s == "XYZ" ? px(500) : 0; });
  book.set("ai_trader", [](const std::string &s) { return s == "XYZ" ? px(1000) : 0; });
  book.set("hold_ai", [](const std::string &s) { return s == "XYZ" ? px(300) : 0; });
  book.set("me", [](const std::string &) { return px(99999); });
  book.set_ai("ai_trader", true);
  book.set_ai("hold_ai", true);
  book.set_ai("tam", false);
  TickerHolders rules = book.others("XYZ", "me");
  CHECK_EQ(rules.dollars, px(4500));
  CHECK((rules.cores == std::vector<std::string>{"a", "tam"}));
  TickerHolders ai = book.others("XYZ", "ai_trader");
  CHECK_EQ(ai.dollars, px(300));
  CHECK((ai.cores == std::vector<std::string>{"hold_ai"}));
}

// The shared book: the other cores only (AI and hold cores count as holders); every first answer kept in the
// record, and a second source over the same record (a restart) answers from it, whatever the book says now
TEST(ticker_cap_book_and_replay_record) {
  TickerExposure book;
  book.set("a", [](const std::string &s) { return s == "XYZ" ? px(4000) : 0; });
  book.set("ai_trader", [](const std::string &s) { return s == "XYZ" ? px(1000) : 0; });
  book.set("me", [](const std::string &) { return px(99999); });
  TickerHolders h = book.others("XYZ", "me");
  CHECK_EQ(h.dollars, px(5000));
  CHECK_EQ(h.cores.size(), size_t(2));
  CHECK_EQ(book.others("ABC", "me").cores.size(), size_t(0));
  std::string d = osa_test::scratch("tc_rec");
  TickerCapSettings s;
  {
    BookTickerCap one(&book, &s, "me", d + "/inputs.jsonl");
    CHECK_EQ(one.others("XYZ", 100).dollars, px(5000));
  }
  TickerExposure empty;
  BookTickerCap two(&empty, &s, "me", d + "/inputs.jsonl");
  CHECK_EQ(two.others("XYZ", 100).dollars, px(5000));   // the recorded answer
  CHECK_EQ(two.others("XYZ", 160).dollars, 0);          // a new minute asks the (empty) book
}

// Two cores of one manager buy the same ticker at the same minute. Core "a" goes first (its working entry is its
// exposure); "b" is over max_cores_per_ticker 1. Shadow: both buy, b logs it and the status counts it. Enforce: b is
// refused and never buys; a is unchanged.
namespace {
struct Two {
  std::string osa, prod_root;
  Two(const std::string &n, const std::string &cap) : osa(osa_test::scratch(n + "_osa")), prod_root(osa_test::scratch(n + "_prod_root")) {
    fs::create_directories(osa + "/cores/x/screeners/sip/reports");
    fs::create_directories(osa + "/var/osa_sip/cache/bars1m/2026-12-11");
    for(const char *name : {"a", "b"}) {
      J j;
      read_json(std::string(OSA_BUILD_REPO) + "/cores/public_simple/core.json", j);
      j["name"] = name;
      j["osa_core"] = "x";
      j["simple"]["regime_mode"] = "shadow";
      fs::create_directories(prod_root + "/cores/" + name);
      std::ofstream(prod_root + "/cores/" + name + "/core.json") << j.dump(2);
    }
    fs::create_directories(prod_root + "/etc");
    std::ofstream(prod_root + "/etc/ticker_cap.json") << cap;
    std::ofstream(osa + "/cores/x/screeners/sip/reports/sip_daytrade_top10.csv")
        << "Ticker,Buy_Start,Add_Price,Stop_Exit,Sell_Target_1,Sell_Target_2,Reward_Risk,Day_Trade_Score,Direction\n"
           "AAA,10.00,,9.50,11.00,12.00,2,50,Bullish\n";
    J a = J::array();
    for(int m = 9 * 60 + 30; m < 16 * 60; m++) {
      Ts t = cal::from_et(scen::day(), m);
      char iso[32];
      time_t tt = t;
      strftime(iso, sizeof iso, "%Y-%m-%dT%H:%M:%SZ", gmtime(&tt));
      a.push_back(J{{"t", iso}, {"o", 10.0}, {"h", 10.0}, {"l", 10.0}, {"c", 10.0}, {"v", 100}});
    }
    std::ofstream(osa + "/var/osa_sip/cache/bars1m/2026-12-11/AAA.json") << a.dump();
  }
  ManagerOptions opts() const {
    ManagerOptions o;
    o.prod_data = prod_root;
    o.osa_data = osa;
    o.repo = OSA_BUILD_REPO;
    o.run_jobs = false;
    o.memory = false;
    o.scoring = false;
    return o;
  }
  void run(SipManager &m, int from, int to) {
    for(int mm = from; mm <= to; mm++) m.cycle(cal::from_et(scen::day(), mm) + 30);
  }
  std::vector<std::string> fills(const std::string &core) const { return scen::fills(prod_root + "/cores/" + core + "/2026-12-11"); }
};
}  // namespace

TEST(ticker_cap_two_cores_shadow) {
  Two w("tc_two_sh", R"({"mode": "shadow", "max_cores_per_ticker": 1, "max_dollars_per_ticker": 0})");
  SipManager m(w.opts());
  w.run(m, 9 * 60 + 25, 11 * 60);
  CHECK(!w.fills("a").empty());
  CHECK(!w.fills("b").empty());   // shadow: b buys as it would without the cap
  CHECK(!w.fills("a").empty() && !w.fills("b").empty() && w.fills("a")[0] == w.fills("b")[0]);
  std::vector<J> db = cap_decisions(w.prod_root + "/cores/b/2026-12-11");
  CHECK_EQ(db.size(), size_t(1));
  if(!db.empty()) {
    CHECK_EQ(db[0].value("filter", ""), std::string("shadow_would_refuse"));
    CHECK(db[0]["others"] == J::array({"a"}));
  }
  CHECK(cap_decisions(w.prod_root + "/cores/a/2026-12-11").empty());
  J st = m.status(cal::from_et(scen::day(), 11 * 60));
  CHECK_EQ(st["ticker_cap"]["mode"].get<std::string>(), std::string("shadow"));
  CHECK_EQ(st["ticker_cap"]["shadow_would_refuse"].get<int>(), 1);
  CHECK_EQ(st["cores"]["b"]["ticker_cap"]["shadow_would_refuse"].get<int>(), 1);
}

TEST(ticker_cap_two_cores_enforce_and_restart) {
  const char *cap = R"({"mode": "enforce", "max_cores_per_ticker": 1, "max_dollars_per_ticker": 0})";
  Two w("tc_two_en", cap);
  {
    SipManager m(w.opts());
    w.run(m, 9 * 60 + 25, 10 * 60 + 30);
    CHECK(!w.fills("a").empty());
    CHECK(w.fills("b").empty());
    CHECK_EQ(m.status(cal::from_et(scen::day(), 10 * 60 + 30))["ticker_cap"]["refused"].get<int>(), 1);
  }
  std::string before;
  read_text(w.prod_root + "/cores/b/2026-12-11/journal.jsonl", before);
  {   // a restart replays b's day from inputs.jsonl: the same answers, the same journal so far
    SipManager m(w.opts());
    w.run(m, 10 * 60 + 31, 10 * 60 + 31);
    std::string after;
    read_text(w.prod_root + "/cores/b/2026-12-11/journal.jsonl", after);
    CHECK(after.rfind(before, 0) == 0);
    CHECK(w.fills("b").empty());
  }
}

TEST_MAIN()
