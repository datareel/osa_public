// SPDX-License-Identifier: GPL-3.0-or-later
// trade_memory on the TAM / FAM hold cores (CHANGELOG A12, docs/hold_plans.md "Trade memory"): the hold record (round
// trip through JSON; old records read the new fields as unknown), the lookup (closed holds of earlier days only, holds
// never matched with day trades), shadow on a hold core (the same fills with and without it; the lookup logged to
// hold/decisions.jsonl and counted in the status; the closed hold recorded), the settings (memory allowed on
// tam_rules / fam_rules, shadow only, off without a block), the seed from the old OSA's hold books, and the report.
#include <fstream>

#include "hold_manager.h"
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

// A plan in the old OSA's plan book shape (as test_hold.cpp), with the model's rating
J plan_json(const std::string &id, const std::string &sym, const std::string &issued, double entry_high, double stop,
            std::vector<std::pair<double, double>> targets, const std::string &entry_by, const std::string &max_hold,
            const std::string &rating = "BUY", double score = 72) {
  J t = J::array();
  for(auto &x : targets) t.push_back(J{{"label", "Sell"}, {"price", x.first}, {"part", x.second}});
  return J{{"id", id},           {"model", "tam"},        {"product", sym},      {"issued", issued},   {"score", score},
           {"rating", rating},   {"entry_low", entry_high * 0.98}, {"entry_high", entry_high}, {"entry_by", entry_by},
           {"entry_weight", 0.5}, {"adds", J::array()},    {"stop", stop},        {"stop_rule", "low"}, {"targets", t},
           {"time_stop", nullptr}, {"max_hold", max_hold}, {"breakeven_after", 1}, {"status", "OPEN"}, {"closed", nullptr},
           {"close_reason", ""}};
}

class MemSource : public HoldSource {
public:
  std::vector<HoldPlan> list;
  std::map<std::string, std::map<std::string, Bar>> bars;
  void add(const J &p) {
    HoldPlan x;
    std::string why;
    if(!parse_hold_plan(p, x, &why)) std::cout << "bad test plan: " << why << "\n";
    list.push_back(x);
  }
  void bar(const std::string &s, const char *day, double o, double h, double l, double c) {
    bars[s][day] = daily_bar(D(day), o, h, l, c, 100000);
  }
  bool plans(std::vector<HoldPlan> &out, std::string *) override {
    out = list;
    return true;
  }
  bool bar(const std::string &s, const cal::Date &d, Bar &out) override {
    auto it = bars.find(s);
    if(it == bars.end() || !it->second.count(cal::iso(d))) return false;
    out = it->second.at(cal::iso(d));
    return true;
  }
};

// TAM AAA (test_hold.cpp golden_tam_entry_target_breakeven_stop): BUY 50 @ 50.00 on 12/08, Sell 1 17 @ 55.00 on
// 12/10, the break-even stop sells 33 @ 50.03 on 12/11: realized +85.99, closed "stop 50.03 hit"
void aaa(MemSource &src) {
  src.add(plan_json("tam-AAA", "AAA", "2026-12-07T20:30:00-05:00", 50.00, 45.00, {{55.00, 1.0 / 3}, {60.00, 0.5}, {70.00, 1.0}},
                    "2026-12-11T16:00:00-05:00", "2027-06-01T16:00:00-04:00"));
  src.bar("AAA", "2026-12-07", 50.00, 50.80, 49.90, 50.50);
  src.bar("AAA", "2026-12-08", 50.80, 51.00, 49.80, 50.20);
  src.bar("AAA", "2026-12-09", 51.00, 53.00, 50.50, 52.00);
  src.bar("AAA", "2026-12-10", 53.00, 55.50, 52.80, 55.20);
  src.bar("AAA", "2026-12-11", 54.00, 54.50, 49.00, 49.50);
}

// A data root with one hold core "h" (the repo's core.json), its manager, a source and (optionally) the store
struct World {
  std::string prod_root;
  MemSource src;
  std::unique_ptr<CoreHost> host;
  std::unique_ptr<HoldManager> mgr;
  World(const std::string &n, const std::string &repo_core, TradeMemory *mem, std::function<void(J &)> edit = nullptr)
      : prod_root(osa_test::scratch(n)) {
    J j;
    read_json(std::string(OSA_BUILD_REPO) + "/cores/" + repo_core + "/core.json", j);
    j["name"] = "h";
    if(edit) edit(j);
    fs::create_directories(prod_root + "/cores/h");
    std::ofstream(prod_root + "/cores/h/core.json") << j.dump(2);
    host = std::make_unique<CoreHost>(prod_root, false);
    mgr = std::make_unique<HoldManager>(*host, HoldManagerOptions{prod_root, "/nonexistent", OSA_BUILD_REPO});
    mgr->set_source("h", &src);
    if(mem) mgr->set_trade_memory(mem, [](const std::string &) { return std::string("bull"); });
  }
  void day(const char *d) {
    mgr->cycle(AT(d, 9, 45));
    mgr->cycle(AT(d, 16, 45));
  }
  const HoldCore &core() const { return *mgr->cores().at("h"); }
  std::vector<std::string> fills() const {
    std::vector<std::string> v;
    for(const J &r : read_jsonl(prod_root + "/cores/h/hold/journal.jsonl"))
      if(r.value("type", "") == "fill" || r.value("type", "") == "order" || r.value("type", "") == "refused")
        v.push_back(r.value("type", "") + " " + r.value("side", "") + " " + std::to_string(r.value("qty", 0LL)) + " " +
                    r.value("leg", "") + " " + r.value("time", ""));
    return v;
  }
  std::vector<J> decisions() const { return read_jsonl(prod_root + "/cores/h/hold/decisions.jsonl"); }
};

// a closed hold record (tam_rules, rating buy, entry 50.00 -> 50up)
TradeRecord hold_rec(const std::string &day, const std::string &id, double pnl, double r, const std::string &model = "tam_rules") {
  TradeRecord t;
  t.core = "other";
  t.model = model;
  t.day = day;
  t.symbol = "S" + id;
  t.plan_id = id;
  t.setup = "buy";
  t.entry_bucket = "open";
  t.price_band = "50up";
  t.gap_bucket = t.rvol_bucket = t.news = "unknown";
  t.regime = "bull";
  t.score_band = "70_80";
  t.entry_day = "2026-11-20";
  t.exit_reason = "stop 45.00 hit";
  t.hold_days = 5;
  cal::Date d;
  cal::parse_date(day, d);
  t.closed = cal::from_et(d, 960);
  t.entered = t.closed - 5 * 86400;
  t.pnl = pnl;
  t.r_mult = r;
  return t;
}

}  // namespace

// ---------------- the record ----------------

// a hold record's fields round trip; a day trade's line has none of them (the same line as before they existed); an
// old line reads them as unknown and is not a hold
TEST(hold_record_round_trip) {
  TradeRecord h = hold_rec("2026-12-09", "tam-ABC-1", 123.45, 0.8);
  J j = h.to_json();
  CHECK(j["plan_id"] == "tam-ABC-1" && j["hold_days"] == 5 && j["score_band"] == "70_80" && j["exit_reason"] == "stop 45.00 hit");
  CHECK_EQ(j["id"].get<std::string>(), h.id());
  CHECK(h.id().find("|tam-ABC-1") != std::string::npos);
  TradeRecord b;
  CHECK(TradeRecord::from_json(j, b));
  CHECK(b.is_hold() && b.plan_id == h.plan_id && b.hold_days == 5 && b.score_band == "70_80" && b.entry_day == "2026-11-20" &&
        b.exit_reason == h.exit_reason && b.setup == "buy" && b.model == "tam_rules" && b.side == "long");
  CHECK(b.to_json() == j);
  // a long day trade: no hold keys and no side key
  TradeRecord d = h;
  d.plan_id.clear();
  J dj = d.to_json();
  for(const char *k : {"plan_id", "hold_days", "score_band", "entry_day", "exit_reason", "side"}) CHECK(!dj.contains(k));
  // a line written before the fields existed
  J old{{"id", "c|2026-12-01|X|1"}, {"core", "c"}, {"model", "sip_rules"}, {"day", "2026-12-01"}, {"symbol", "X"}, {"closed", 1}};
  TradeRecord o;
  CHECK(TradeRecord::from_json(old, o));
  CHECK(!o.is_hold() && o.hold_days == -1 && o.score_band == "unknown" && o.entry_day == "unknown" &&
        o.exit_reason == "unknown" && o.side == "long");
  CHECK_EQ(o.id(), std::string("c|2026-12-01|X|1"));
  // a short day trade keeps its side
  TradeRecord s = d;
  s.side = "short";
  TradeRecord s2;
  CHECK(TradeRecord::from_json(s.to_json(), s2) && s2.side == "short" && !s2.is_hold());
  CHECK(score_band(0) == "unknown" && score_band(55) == "50_60" && score_band(72.5) == "70_80" && score_band(95) == "90up");
}

// ---------------- the lookup ----------------

// on 12/10: holds closed 12/09 (and inside the lookback) count; closed 12/10 or later never; a day trade never matches a
// hold query, and a hold never matches a day trade query
TEST(hold_lookup_no_look_ahead) {
  std::string dir = osa_test::scratch("hm_lookahead");
  TradeMemory m(dir + "/t.jsonl");
  m.add(hold_rec("2026-12-09", "p1", -100, -1));
  m.add(hold_rec("2026-12-09", "p2", 50, 0.5));
  m.add(hold_rec("2026-12-10", "p3", -100, -1));   // today: not seen
  m.add(hold_rec("2026-12-11", "p4", -100, -1));   // later: not seen
  m.add(hold_rec("2025-01-02", "p5", -100, -1));   // outside the lookback
  TradeRecord day = hold_rec("2026-12-09", "x", -100, -1);
  day.plan_id.clear();
  day.model = "tam_rules";
  m.add(day);   // a day trade with the same key values
  TradeRecord q = hold_rec("2026-12-10", "q", 0, 0);
  std::vector<std::string> keys{"model", "setup", "price_band"};
  MemoryStats s = m.lookup(q, keys, D("2026-12-10"), 365);
  CHECK_EQ(s.n, 2);
  CHECK_EQ(s.wins, 1);
  MemoryStats s2 = m.lookup(q, keys, D("2026-12-12"), 365);
  CHECK_EQ(s2.n, 4);   // p1 p2 p3 p4 by 12/12
  TradeRecord dq = q;
  dq.plan_id.clear();
  CHECK_EQ(m.lookup(dq, keys, D("2026-12-12"), 365).n, 1);   // the day trade only
  TradeRecord fq = q;
  fq.model = "fam_rules";
  CHECK_EQ(m.lookup(fq, keys, D("2026-12-12"), 365).n, 0);   // model is a key: no TAM holds
}

// ---------------- shadow on a hold core ----------------

// 12 losing TAM holds (buy, 50up) closed 12/05 and one closed 12/08 (the adoption day: not seen) make AAA's lookup on
// 12/08 poor. Shadow: the same orders and fills as a core with no memory, the lookup logged (applied false), the status
// counts it, and AAA's own close on 12/11 is recorded (realized 85.99, R = 85.99 / (2,500 - 50 x 45) = 0.344; the entry is
// entry_weight 0.5 of plan_dollars while the core averages down, the old OSA's sizing)
TEST(shadow_never_changes_an_order_on_hold_cores) {
  std::string dir = osa_test::scratch("hm_shadow_store");
  TradeMemory m(dir + "/t.jsonl");
  for(int i = 0; i < 12; i++) m.add(hold_rec("2026-12-05", "loser" + std::to_string(i), -200, -1));
  m.add(hold_rec("2026-12-08", "sameday", -200, -1));
  World plain("hm_plain", "tam_public", nullptr), mem("hm_mem", "tam_public", &m);
  aaa(plain.src);
  aaa(mem.src);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"}) {
    plain.day(d);
    mem.day(d);
  }
  CHECK(!plain.fills().empty());
  CHECK(plain.fills() == mem.fills());
  CHECK_EQ(plain.core().book().realized(), mem.core().book().realized());
  CHECK_EQ(mem.core().book().realized(), px(85.99));
  CHECK(plain.decisions().empty());
  std::vector<J> md = mem.decisions();
  CHECK_EQ(md.size(), 1u);
  if(!md.empty()) {
    CHECK(md[0]["type"] == "memory" && md[0]["plan_id"] == "tam-AAA" && md[0]["day"] == "2026-12-08");
    CHECK(md[0]["verdict"] == "poor" && md[0]["action"] == "skip" && md[0]["applied"] == false && md[0]["mode"] == "shadow");
    CHECK(md[0]["stats"]["matches"] == 12);
    CHECK(md[0]["keys"]["setup"] == "buy" && md[0]["keys"]["price_band"] == "50up" && md[0]["keys"]["model"] == "tam_rules");
  }
  J st = mem.core().status(AT("2026-12-11", 17, 0));
  CHECK(st.contains("memory") && st["memory"]["applied"] == 0 && st["memory"]["recorded"] == 1);
  CHECK(!plain.core().status(AT("2026-12-11", 17, 0)).contains("memory"));
  const TradeRecord *aaa_rec = nullptr;
  for(const TradeRecord &r : m.records())
    if(r.plan_id == "tam-AAA") aaa_rec = &r;
  CHECK(aaa_rec != nullptr);
  if(aaa_rec) {
    CHECK(aaa_rec->core == "h" && aaa_rec->model == "tam_rules" && aaa_rec->day == "2026-12-11" && aaa_rec->entry_day == "2026-12-08");
    CHECK(aaa_rec->setup == "buy" && aaa_rec->price_band == "50up" && aaa_rec->score_band == "70_80" && aaa_rec->regime == "bull");
    CHECK_EQ(aaa_rec->hold_days, 3);
    CHECK(std::fabs(aaa_rec->pnl - 85.99) < 1e-6);
    CHECK(std::fabs(aaa_rec->r_mult - 85.99 / 250.0) < 1e-6);
    CHECK(aaa_rec->exit_reason == "stop 50.03 hit" && aaa_rec->source == "osa");
  }
  // the next evening scans the closed list again: nothing new
  size_t n = m.records().size();
  mem.mgr->cycle(AT("2026-12-14", 9, 45));
  mem.mgr->cycle(AT("2026-12-14", 16, 45));
  CHECK_EQ(m.records().size(), n);
  // the report: the poor lookup matched to AAA's close: skip would have cost 85.99
  J rep = memory_report(mem.prod_root, m);
  CHECK(rep["cores"].contains("h"));
  if(rep["cores"].contains("h")) {
    CHECK(rep["cores"]["h"]["kind"] == "hold" && rep["cores"]["h"]["lookups"] == 1 && rep["cores"]["h"]["poor"] == 1);
    CHECK(rep["cores"]["h"]["poor_that_traded"] == 1 && rep["cores"]["h"]["enforce_would_save"] == -85.99);
  }
}

// a hold core without a memory block: no lookup and no record even with the store
TEST(hold_core_without_a_block_is_off) {
  std::string dir = osa_test::scratch("hm_off_store");
  TradeMemory m(dir + "/t.jsonl");
  World w("hm_off", "tam_public", &m, [](J &j) { j.erase("memory"); });
  aaa(w.src);
  for(const char *d : {"2026-12-08", "2026-12-09", "2026-12-10", "2026-12-11"}) w.day(d);
  CHECK(w.decisions().empty());
  CHECK(m.records().empty());
}

// ---------------- the settings ----------------

TEST(settings_accept_memory_on_hold_cores) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

// ---------------- the seed from the old OSA's hold books ----------------

namespace {
// a closed position in the old OSA's hold book shape (hold_trader.h retire)
J closed_pos(const std::string &pid, const std::string &sym, const std::string &entered, const std::string &closed, double qty,
             double price, double realized, double stop, const std::string &reason) {
  return J{{"plan_id", pid},
           {"ticker", sym},
           {"status", "closed"},
           {"entered", entered},
           {"closed", closed},
           {"close_reason", reason},
           {"bought_value", qty * price},
           {"cost", 0.0},
           {"shares", 0},
           {"realized", realized},
           {"plan_stop", stop},
           {"orders", J{{"c1", J{{"leg", "e"}, {"side", "BUY"}, {"filled_qty", qty}, {"filled_price", price}}},
                        {"c2", J{{"leg", "sl"}, {"side", "SELL"}, {"filled_qty", qty}, {"filled_price", 1.0}}}}}};
}
}  // namespace

// the main TAM book: AAA 100 @ 20.00 (stop 18: risk 200), closed 12/04 +150 (R 0.75), rating PULLBACK score 64 from the
// plan book; BBB never bought (skipped); a FAM dev core (private_rules) book: CCC 10 @ 120.00, closed 12/09 -60, no plan left
// in the plan book (setup unknown). Seeded once; a second seed adds nothing; a core filter picks one book.
TEST(seed_from_hold_ledger_fixture) {   // not in the public tree: it runs a private core's own settings, which this tree ships as a stub (see cpp/tests/README.md)
}

TEST_MAIN()
