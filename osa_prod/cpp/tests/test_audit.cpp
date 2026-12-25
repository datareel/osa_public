// SPDX-License-Identifier: GPL-3.0-or-later
// The audit trail (docs/audit.md): the default sink's hash chain verifies on a normal day and across days; an edited
// byte, a deleted line, a reordered line and a broken cross-day link are each found; a scripted scenario drives every
// path and each event type is emitted exactly once by its step; a sink that cannot write raises one alert and the
// trading goes on; two writers keep one chain; a restart's replay (Quiet) emits nothing.
#include <fcntl.h>
#include <sys/file.h>
#include <unistd.h>

#include <chrono>
#include <filesystem>
#include <fstream>
#include <set>

#include "audit.h"
#include "audit_chain.h"
#include "broker_switches.h"
#include "core_host.h"
#include "live_guard.h"
#include "live_limits.h"
#include "manual_orders.h"
#include "scenario.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

// A clock the test moves
struct Clock {
  Ts t = scen::at(9, 0);
  std::function<Ts()> fn() {
    return [this] { return t; };
  }
};

std::shared_ptr<audit::JsonlChainSink> chain(const std::string &dir, Clock &c, const std::string &alerts = "") {
  audit::ChainOptions o;
  o.dir = dir;
  o.alerts_path = alerts;
  o.clock = c.fn();
  o.lock_wait_ms = 50;
  return std::make_shared<audit::JsonlChainSink>(o);
}

audit::AuditEvent event(const char *type, const std::string &core, int n) {
  audit::AuditEvent e;
  e.type = type;
  e.epoch = scen::at(10, 0) + n;
  e.core = core;
  e.actor = audit::kManager;
  e.payload = J{{"n", n}, {"price", 10.25}, {"text", "a \"quoted\" note"}};
  return e;
}

std::vector<std::string> lines_of(const std::string &path) {
  std::vector<std::string> v;
  std::ifstream f(path);
  std::string l;
  while(std::getline(f, l)) v.push_back(l);
  return v;
}

void write_lines(const std::string &path, const std::vector<std::string> &v) {
  std::string t;
  for(const std::string &l : v) t += l + "\n";
  atomic_write(path, t);
}

bool has(const std::string &s, const std::string &w) { return s.find(w) != std::string::npos; }

// Two days of records: 2026-12-10 (4 events, then its seal) and 2026-12-11 (3 events)
std::string two_days(const std::string &name) {
  std::string dir = osa_test::scratch(name) + "/audit";
  Clock c;
  c.t = cal::from_et(cal::Date{2026, 12, 10}, 600);
  auto s = chain(dir, c);
  for(int i = 0; i < 4; i++) s->emit(event(audit::kOrderPlaced, "a", i));
  c.t = cal::from_et(cal::Date{2026, 12, 11}, 600);
  for(int i = 0; i < 3; i++) s->emit(event(audit::kFill, "a", 10 + i));
  return dir;
}

// Records the events in memory (the scenario's sink)
struct Recorder : audit::AuditSink {
  std::vector<audit::AuditEvent> ev;
  void emit(const audit::AuditEvent &e) noexcept override { ev.push_back(e); }
  int count(const std::string &type) const {
    int n = 0;
    for(const auto &e : ev) n += e.type == type;
    return n;
  }
};

}  // namespace

TEST(chain_verifies_on_a_normal_day) {
  std::string dir = osa_test::scratch("audit_ok") + "/audit";
  Clock c;
  auto s = chain(dir, c);
  for(int i = 0; i < 20; i++) s->emit(event(i % 2 ? audit::kFill : audit::kOrderPlaced, "open_momentum", i));
  CHECK_EQ(s->failures(), 0);
  audit::VerifyResult r = audit::verify_all(dir);
  CHECK(r.ok);
  CHECK_EQ(r.records, 20);
  CHECK_EQ(r.days, 1);
  CHECK(audit::verify_day(dir, "2026-12-11").ok);
  // the record: the canonical line's hash, chained to the one before; the first chains to the genesis
  std::vector<std::string> ls = lines_of(dir + "/2026-12-11.jsonl");
  CHECK_EQ(ls.size(), size_t(20));
  J first = J::parse(ls[0]), second = J::parse(ls[1]);
  CHECK_EQ(first["prev"].get<std::string>(), std::string(audit::kGenesis));
  CHECK_EQ(second["prev"].get<std::string>(), first["hash"].get<std::string>());
  CHECK_EQ(first["seq"].get<int>(), 1);
  CHECK_EQ(first["type"].get<std::string>(), std::string("order_placed"));
  CHECK_EQ(first["time"].get<std::string>(), cal::et_iso(scen::at(10, 0)));
  CHECK_EQ(first["epoch"].get<Ts>(), scen::at(10, 0));
  CHECK_EQ(first["actor"].get<std::string>(), std::string("manager"));
  CHECK_EQ(first["payload"]["text"].get<std::string>(), std::string("a \"quoted\" note"));
  J nohash = first;
  nohash.erase("hash");
  CHECK_EQ(audit::sha256_hex(audit::canonical_line(nohash)), first["hash"].get<std::string>());
  CHECK_EQ(audit::sha256_hex("abc"), std::string("ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"));
  CHECK_EQ(r.text(), std::string("OK: 1 day(s), 20 record(s)"));
}

TEST(day_end_seal_and_cross_day_link) {
  std::string dir = two_days("audit_days");
  CHECK(audit::verify_all(dir).ok);
  CHECK_EQ(audit::verify_all(dir).records, 7);
  CHECK(audit::verify_day(dir, "2026-12-10").ok);
  CHECK(audit::verify_day(dir, "2026-12-11").ok);
  std::vector<std::string> d1 = lines_of(dir + "/2026-12-10.jsonl"), d2 = lines_of(dir + "/2026-12-11.jsonl");
  CHECK_EQ(d1.size(), size_t(5));   // 4 events + the seal
  J seal = J::parse(d1.back());
  CHECK_EQ(seal["type"].get<std::string>(), std::string("day_seal"));
  CHECK_EQ(seal["payload"]["records"].get<int>(), 4);
  CHECK_EQ(seal["payload"]["last_hash"].get<std::string>(), J::parse(d1[3])["hash"].get<std::string>());
  CHECK_EQ(J::parse(d2[0])["prev"].get<std::string>(), seal["hash"].get<std::string>());   // day 2 chains to the seal
  // a sealed day takes nothing more; sealing again changes nothing
  Clock c;
  c.t = cal::from_et(cal::Date{2026, 12, 12}, 30);
  auto s = chain(dir, c);
  CHECK(s->seal_before("2026-12-12"));
  CHECK_EQ(lines_of(dir + "/2026-12-11.jsonl").size(), size_t(4));   // 12-11 sealed now
  CHECK(s->seal_before("2026-12-12"));
  CHECK_EQ(lines_of(dir + "/2026-12-11.jsonl").size(), size_t(4));
  CHECK(audit::verify_all(dir).ok);
  // the manager's tick seals at the day change too
  std::string dir2 = osa_test::scratch("audit_tick") + "/audit";
  Clock c2;
  c2.t = cal::from_et(cal::Date{2026, 12, 10}, 600);
  auto s2 = chain(dir2, c2);
  s2->emit(event(audit::kHalt, "", 1));
  s2->tick(cal::from_et(cal::Date{2026, 12, 11}, 1));
  CHECK_EQ(J::parse(lines_of(dir2 + "/2026-12-10.jsonl").back())["type"].get<std::string>(), std::string("day_seal"));
}

TEST(tamper_edited_byte_is_found) {
  std::string dir = osa_test::scratch("audit_edit") + "/audit";
  Clock c;
  auto s = chain(dir, c);
  for(int i = 0; i < 5; i++) s->emit(event(audit::kFill, "a", i));
  std::string path = dir + "/2026-12-11.jsonl";
  std::vector<std::string> ls = lines_of(path);
  size_t at = ls[2].find("10.25");
  CHECK(at != std::string::npos);
  ls[2][at + 3] = '9';   // 10.25 -> 10.95: one byte
  write_lines(path, ls);
  audit::VerifyResult r = audit::verify_all(dir);
  CHECK(!r.ok);
  CHECK_EQ(r.line, 3);
  CHECK(has(r.why, "edited"));
  CHECK(has(r.text(), "BROKEN 2026-12-11.jsonl:3:"));
  // re-hashing the edited line does not hide it: the next line's prev no longer matches
  J j = J::parse(ls[2]);
  j.erase("hash");
  ls[2] = audit::chained_line(audit::canonical_line(j));
  write_lines(path, ls);
  r = audit::verify_day(dir, "2026-12-11");
  CHECK(!r.ok);
  CHECK_EQ(r.line, 4);
  CHECK(has(r.why, "prev does not match"));
  // an edit of the last line (nothing after it) is found by its own hash
  std::vector<std::string> l2 = lines_of(path);
  l2.back()[l2.back().find("\"core\":\"a\"") + 8] = 'b';
  write_lines(path, l2);
  CHECK(!audit::verify_all(dir).ok);
}

TEST(tamper_deleted_line_is_found) {
  std::string dir = osa_test::scratch("audit_del") + "/audit";
  Clock c;
  auto s = chain(dir, c);
  for(int i = 0; i < 5; i++) s->emit(event(audit::kFill, "a", i));
  std::string path = dir + "/2026-12-11.jsonl";
  std::vector<std::string> ls = lines_of(path);
  ls.erase(ls.begin() + 1);
  write_lines(path, ls);
  audit::VerifyResult r = audit::verify_all(dir);
  CHECK(!r.ok);
  CHECK_EQ(r.line, 2);
  CHECK(has(r.why, "deleted"));
  // the last line deleted: the day before the next day's link
  std::string dir2 = two_days("audit_del2");
  std::vector<std::string> d1 = lines_of(dir2 + "/2026-12-10.jsonl");
  d1.pop_back();   // the seal
  write_lines(dir2 + "/2026-12-10.jsonl", d1);
  r = audit::verify_all(dir2);
  CHECK(!r.ok);
  CHECK(has(r.why, "not sealed"));
}

TEST(tamper_reordered_line_is_found) {
  std::string dir = osa_test::scratch("audit_order") + "/audit";
  Clock c;
  auto s = chain(dir, c);
  for(int i = 0; i < 5; i++) s->emit(event(audit::kFill, "a", i));
  std::string path = dir + "/2026-12-11.jsonl";
  std::vector<std::string> ls = lines_of(path);
  std::swap(ls[2], ls[3]);
  write_lines(path, ls);
  audit::VerifyResult r = audit::verify_all(dir);
  CHECK(!r.ok);
  CHECK_EQ(r.line, 3);
  CHECK(has(r.why, "moved"));
}

TEST(tamper_broken_cross_day_link_is_found) {
  // the whole second day re-chained by hand from a wrong start: every line is consistent, only the link is broken
  std::string dir = two_days("audit_link");
  std::string p2 = dir + "/2026-12-11.jsonl";
  std::vector<std::string> ls = lines_of(p2);
  std::string prev = std::string(64, 'f');
  for(std::string &l : ls) {
    J j = J::parse(l);
    j.erase("hash");
    j["prev"] = prev;
    l = audit::chained_line(audit::canonical_line(j), &prev);
  }
  write_lines(p2, ls);
  audit::VerifyResult r = audit::verify_all(dir);
  CHECK(!r.ok);
  CHECK_EQ(r.file, std::string("2026-12-11.jsonl"));
  CHECK_EQ(r.line, 1);
  CHECK(has(r.why, "does not chain to the last record of the day before"));
  CHECK(!audit::verify_day(dir, "2026-12-11").ok);
  CHECK(audit::verify_day(dir, "2026-12-10").ok);
  // a whole day file removed: the next day no longer chains
  std::string dir2 = two_days("audit_link2");
  Clock c;
  c.t = cal::from_et(cal::Date{2026, 12, 14}, 600);
  chain(dir2, c)->emit(event(audit::kResume, "", 1));
  CHECK(audit::verify_all(dir2).ok);
  fs::remove(dir2 + "/2026-12-11.jsonl");
  r = audit::verify_all(dir2);
  CHECK(!r.ok);
  CHECK_EQ(r.file, std::string("2026-12-14.jsonl"));
  // the previous day's seal edited: --day finds the link it gives is not intact
  std::string dir3 = two_days("audit_link3");
  std::vector<std::string> d1 = lines_of(dir3 + "/2026-12-10.jsonl");
  d1.back()[d1.back().find("\"records\":4") + 10] = '5';
  write_lines(dir3 + "/2026-12-10.jsonl", d1);
  r = audit::verify_day(dir3, "2026-12-11");
  CHECK(!r.ok);
  CHECK(has(r.why, "link to the next day"));
}

TEST(two_writers_keep_one_chain) {
  // the manager and an owner's command (osa broker halt) write the same day file: the lock keeps one chain
  std::string dir = osa_test::scratch("audit_two") + "/audit";
  Clock c;
  auto a = chain(dir, c), b = chain(dir, c);
  for(int i = 0; i < 10; i++) (i % 3 ? a : b)->emit(event(audit::kFill, i % 3 ? "a" : "b", i));
  audit::VerifyResult r = audit::verify_all(dir);
  CHECK(r.ok);
  CHECK_EQ(r.records, 10);
}

TEST(scenario_every_event_type_once) {
  auto rec = std::make_shared<Recorder>();
  audit::install(rec);
  std::set<std::string> covered;
  // each step must emit its event type exactly once
  auto step = [&](const char *type, const std::function<void()> &fn) {
    int before = rec->count(type);
    fn();
    int got = rec->count(type) - before;
    if(got != 1) std::cout << "step " << type << ": " << got << " events\n";
    CHECK_EQ(got, 1);
    covered.insert(type);
  };
  const cal::Date day = scen::day();

  // ---- orders, fills, cancels (Session) ----
  CoreConfig rc = scen::core("open_momentum");
  Session s(rc, "", day);
  OrderIntent b;
  b.symbol = "AAA";
  b.side = Side::Buy;
  b.type = OrderType::Limit;
  b.limit = px(10);
  b.qty = 100;
  b.risk_stop = px(9.5);
  b.tag = "b1";
  SubmitResult sr;
  step(audit::kOrderPlaced, [&] { sr = s.submit(b, scen::at(10, 0)); });
  CHECK(sr.ok);
  step(audit::kFill, [&] { s.on_bar("AAA", Bar{scen::at(10, 1), px(10), px(10.1), px(9.9), px(10), 1000}); });
  CHECK_EQ(s.held("AAA"), Qty(100));
  b.symbol = "BBB";
  SubmitResult sb = s.submit(b, scen::at(10, 2));
  step(audit::kCancel, [&] { s.cancel(sb.id, scen::at(10, 3), "test"); });
  CHECK_EQ(rec->ev.back().core, std::string("open_momentum"));
  CHECK_EQ(rec->ev.back().actor, std::string("manager"));

  // ---- stops (Executor) ----
  CoreConfig ec = rc;
  ec.trade.breakeven_at_r = 1.0;
  ec.trade.exit_trail = false;
  Session es(ec, "", day);
  MarketBook book;
  Executor ex;
  {
    StrategyContext ctx(es, book, scen::at(10, 0));
    EntryPlan p;
    p.symbol = "CCC";
    p.buy = px(10);
    p.stop = px(9.5);
    p.t1 = px(12);
    p.t2 = px(12);
    CHECK(ex.offer(ctx, p).status == Offer::Placed);
  }
  step(audit::kStopPlaced, [&] {
    Bar bar{scen::at(10, 1), px(10), px(10.1), px(9.9), px(10), 1000};
    book.add("CCC", bar);
    StrategyContext ctx(es, book, scen::at(10, 2));
    for(const Fill &f : es.on_bar("CCC", bar)) ex.on_fill(ctx, f);
  });
  step(audit::kStopMoved, [&] {
    Bar bar{scen::at(10, 2), px(10), px(10.6), px(10), px(10.5), 1000};   // +1R: the stop to break-even
    book.add("CCC", bar);
    StrategyContext ctx(es, book, scen::at(10, 3));
    for(const Fill &f : es.on_bar("CCC", bar)) ex.on_fill(ctx, f);
    ex.on_bar(ctx, "CCC", bar);
  });

  step(audit::kStopFailed, [&] {   // the executor's refused stop (test_executor.cpp drives it on a venue)
    audit::stop_failed("open_momentum", false, "CCC", "SELL", px(9.5), 100, "broker reject (test)", scen::at(10, 4));
  });

  // ---- manual orders (the runner's manual path: the owner's actor on its orders) ----
  std::unique_ptr<Strategy> st = std::make_unique<SipRulesStrategy>();
  DayRunner run(rc, day, "", st.get(), nullptr, true);
  J buy{{"schema", "manual_order/1"}, {"id", "20261211T100000-aa01"}, {"core", "open_momentum"}, {"action", "buy"},
        {"symbol", "DDD"}, {"shares", 100}, {"limit", 10.0}, {"stop", 9.5}};
  size_t mark = rec->ev.size();
  step(audit::kManualTrade, [&] { CHECK_EQ(run.manual(600, buy).value("status", ""), std::string("placed")); });
  bool owner_order = false;
  for(size_t i = mark; i < rec->ev.size(); i++)
    owner_order = owner_order || (rec->ev[i].type == audit::kOrderPlaced && rec->ev[i].actor == audit::kOwnerManual);
  CHECK(owner_order);
  run.minute(600, {{"DDD", Bar{cal::from_et(day, 600), px(10), px(10.1), px(9.9), px(10), 1000}}}, {});
  CHECK_EQ(run.session().held("DDD"), Qty(100));
  J sell{{"schema", "manual_order/1"}, {"id", "20261211T100200-aa02"}, {"core", "open_momentum"}, {"action", "sell"}, {"symbol", "DDD"}};
  step(audit::kManualSell, [&] { CHECK_EQ(run.manual(602, sell).value("status", ""), std::string("placed")); });
  CHECK_EQ(rec->ev.back().actor, std::string("owner-manual"));
  CHECK_EQ(rec->ev.back().payload["request"]["symbol"].get<std::string>(), std::string("DDD"));
  // a hold core's manual sale goes the same way (HoldCore::manual): checked in the hold tests' files; here the helper
  int ms = rec->count(audit::kManualSell);
  audit::manual("tam_rules", J{{"action", "sell"}, {"symbol", "EEE"}}, "refused", "no position in EEE", scen::at(10, 5));
  CHECK_EQ(rec->count(audit::kManualSell), ms + 1);

  // ---- config applied / refused (CoreHost) ----
  std::string root = osa_test::scratch("audit_scn");
  atomic_write(root + "/cores/cfgcore/core.json", J{{"name", "cfgcore"}, {"model", "sip_rules"}}.dump(1));
  CoreHost host(root, false);
  step(audit::kConfigApplied, [&] { host.begin_cycle(scen::at(10, 10)); });
  CHECK_EQ(rec->ev.back().payload["action"].get<std::string>(), std::string("started"));
  atomic_write(root + "/cores/cfgcore/core.json", J{{"name", "cfgcore"}, {"model", "sip_rules"}, {"no_such_key", 1}}.dump(1));
  step(audit::kConfigRefused, [&] { host.begin_cycle(scen::at(10, 11)); });
  {   // the same refused file next cycle: no second event
    int n = rec->count(audit::kConfigRefused);
    host.begin_cycle(scen::at(10, 12));
    CHECK_EQ(rec->count(audit::kConfigRefused), n);
  }

  // ---- promote, live switch (live_limits) ----
  J limits{{"max_position_dollars", 1000}, {"max_total_exposure", 3000}, {"max_risk_per_trade", 50},
           {"max_daily_loss", 100},        {"max_drawdown_from_peak", 150}, {"min_price", 1},
           {"max_price", 100},             {"max_shares", 500},            {"max_open_positions", 2},
           {"max_orders_per_minute", 5},   {"max_orders_per_day", 10}};
  atomic_write(live_limits_path(root), limits.dump(1));
  J pj{{"name", "p3"}, {"run_mode", "paper"}, {"broker", "alpaca"}, {"model", "sip_rules"},
       {"settings", {{"max_position_dollars", 900}, {"max_risk_per_trade", 40}, {"max_daily_loss", 80}, {"max_total_exposure", 2000},
                     {"max_open_positions", 2}, {"max_shares", 400}, {"min_price", 2}, {"max_price", 50}}}};
  atomic_write(root + "/cores/p3/core.json", pj.dump(1));
  step(audit::kPromote, [&] { CHECK(promote_core(OSA_BUILD_REPO, root, "p3", "2026-12-11", "2026-12-11T10:15:00").ok); });
  CHECK_EQ(rec->ev.back().epoch, scen::at(10, 15));
  CHECK_EQ(rec->ev.back().actor, std::string("owner-manual"));
  CoreConfig pc;
  std::vector<std::string> errs;
  CHECK(load_core_config(pj, pc, errs));
  atomic_write(live_switch_path(root), J{{"p3", "paper"}}.dump());
  step(audit::kLiveSwitch, [&] { CHECK(prod_gate(pc, root).use_broker); });
  CHECK_EQ(rec->ev.back().payload["to"].get<std::string>(), std::string("paper"));
  {   // read again unchanged: no event; turned off: one
    int n = rec->count(audit::kLiveSwitch);
    prod_gate(pc, root);
    CHECK_EQ(rec->count(audit::kLiveSwitch), n);
    atomic_write(live_switch_path(root), J{{"p3", "off"}}.dump());
    prod_gate(pc, root);
    CHECK_EQ(rec->count(audit::kLiveSwitch), n + 1);
    CHECK_EQ(rec->ev.back().payload["on"].get<bool>(), false);
  }

  // ---- breaker trip (LiveGuard) ----
  {
    struct Venue : OrderVenue {
      explicit Venue(GuardOptions o) : g(std::move(o)) {}
      LiveGuard g;
      std::string pre_submit(const OrderIntent &o, const Session &se, Ts now) override { return g.check(o, se, now); }
      std::string send(const Order &, Session &, Ts) override { return ""; }
      bool cancel(const Order &, Session &, Ts) override { return true; }
      std::vector<Fill> poll(Session &se, Ts now, const std::map<std::string, Px> &last) override {
        g.on_cycle(se, now, last);
        return {};
      }
      std::string describe() const override { return "test"; }
    };
    LiveLimits l;
    std::vector<std::string> e;
    CHECK(load_live_limits(live_limits_path(root), l, e));
    GuardOptions o;
    o.root = root;
    o.core = "p3";
    o.account = "test/paper";
    o.cfg = pc;
    o.limits = effective_limits(pc, l);
    CoreConfig gc = pc;
    gc.trade = o.limits.trade;
    Session gs(gc, "", day);
    Venue v(o);
    gs.set_venue(&v);
    Ts t = scen::at(10, 20);
    OrderIntent en = b;
    en.symbol = "FFF";
    en.qty = 50;
    en.risk_stop = px(9.5);
    SubmitResult x = gs.submit(en, t);
    CHECK(x.ok);
    gs.external_fill(x.id, 50, px(10), t + 30, true);
    step(audit::kBreakerTrip, [&] { gs.cycle(t + 60, {{"FFF", px(7.9)}}); });   // -105: over max_daily_loss
    CHECK(v.g.tripped());
  }

  // ---- kill switch (broker_switches) ----
  std::string err;
  step(audit::kHalt, [&] { CHECK(set_halt(root, "test halt", scen::at(10, 30), err)); });
  step(audit::kResume, [&] { CHECK(clear_halt(root, "RESUME", scen::at(10, 31), err)); });

  // ---- AI decision and memory (models, ai_memory) ----
  {
    CoreConfig ac = scen::core("ai_trader");
    ac.ai.backend = AiBackend::Stub;
    ac.ai.every_min = 1;
    Session as(ac, "", day);
    MarketBook ab;
    AiTraderStrategy ai(std::make_unique<StubModel>(J{{"schema", "trade_plan/1"}, {"entries", J::array()}}), "", "");
    step(audit::kAiDecision, [&] {
      StrategyContext ctx(as, ab, scen::at(10, 40));
      ai.on_minute(ctx);
    });
    CHECK_EQ(rec->ev.back().actor, std::string("ai"));
    CHECK_EQ(rec->ev.back().core, std::string("ai_trader"));
    std::string mdir = osa_test::scratch("audit_mem");
    FilesAiMemory mem(mdir, "ai_trader", MemoryCaps{});
    std::string id, why;
    step(audit::kAiMemorySaved, [&] { CHECK(mem.write_notes_version("2026-12-10", "v1\n", "", "review", scen::at(16, 30), id, &why)); });
    mem.write_notes_version("2026-12-11", "osa_prod\n", "", "review", scen::at(16, 30), id, &why);
    int saved = rec->count(audit::kAiMemorySaved);
    step(audit::kAiMemoryRollback, [&] { CHECK(mem.rollback("2026-12-10_1", scen::at(18, 0), &why)); });
    CHECK_EQ(rec->count(audit::kAiMemorySaved), saved);   // the rollback is one event, not also a "saved"
    CHECK_EQ(rec->ev.back().payload["of"].get<std::string>(), std::string("2026-12-10_1"));
  }

  // ---- the hooks for code on other branches (docs/audit.md "Hooks") ----
  step(audit::kReadinessPass, [&] { audit::hook_readiness(true, J{{"checks", 12}}, scen::at(7, 58)); });
  step(audit::kReadinessFail, [&] { audit::hook_readiness(false, J{{"failed", "bars"}}, scen::at(7, 59)); });
  step(audit::kFeedsOwnerSwitch, [&] { audit::hook_feeds_owner_switch("old_osa", "osa_v2", J::object(), scen::at(8, 0)); });
  step(audit::kTakeoverStep, [&] { audit::hook_takeover_step("jobs_on", J{{"dry_run", true}}, scen::at(8, 1)); });
  step(audit::kDemote, [&] { audit::hook_demote("p3", J{{"why", "test"}}, scen::at(8, 2)); });
  step(audit::kBreakerReset, [&] { audit::hook_breaker_reset("p3", "a new day", scen::at(8, 3)); });
  // the daily anchoring (audit_anchor.h)
  step(audit::kAuditAnchor, [&] { audit::anchor_event(J{{"day", "2026-12-10"}, {"seal_sha256", std::string(64, 'a')}}, scen::at(0, 20)); });
  step(audit::kAutoPauseCleared, [&] { audit::auto_pause_cleared("p3", J{{"red_weeks", 2}}, scen::at(8, 4)); });
  // osa feeds enable|disable (feeds_registry.h)
  step(audit::kFeedChange, [&] { audit::feed_change("news", "wires", false, "not used", J::object(), scen::at(8, 5)); });
  // osa ready release (ready_guard.h, A156)
  step(audit::kReadinessRelease, [&] { audit::readiness_release(J{{"day", "2026-12-10"}, {"reason", "x"}}, scen::at(8, 6)); });

  // every type a caller may emit was driven
  for(const std::string &t : audit::event_types()) {
    if(!covered.count(t)) std::cout << "not covered: " << t << "\n";
    CHECK(covered.count(t) == 1);
  }
  // every event carries a type, a time, an actor
  for(const auto &e : rec->ev) {
    CHECK(audit::known_type(e.type));
    CHECK(e.epoch > 0 && !e.time.empty() && !e.actor.empty());
  }
  audit::install(nullptr);
}

TEST(quiet_replay_emits_nothing) {
  auto rec = std::make_shared<Recorder>();
  audit::install(rec);
  {
    audit::Quiet q;
    audit::halt("x", scen::at(10, 0));
    audit::journal_event("a", false, J{{"type", "order"}, {"id", 1}}, scen::at(10, 0));
  }
  CHECK_EQ(rec->ev.size(), size_t(0));
  audit::halt("x", scen::at(10, 0));
  CHECK_EQ(rec->ev.size(), size_t(1));
  // records that are not audit events (refusals, snapshots, config lines in the journal) are not emitted
  audit::journal_event("a", false, J{{"type", "refused"}}, scen::at(10, 0));
  audit::journal_event("a", false, J{{"type", "snapshot"}}, scen::at(10, 0));
  CHECK_EQ(rec->ev.size(), size_t(1));
  audit::install(nullptr);
  audit::halt("x", scen::at(10, 0));   // no sink: nothing, no error
  CHECK_EQ(rec->ev.size(), size_t(1));
}

TEST(sink_write_failure_does_not_stop_trading) {
  std::string base = osa_test::scratch("audit_fail");
  atomic_write(base + "/not_a_dir", "x\n");   // the audit folder can't be made under a file
  Clock c;
  auto s = chain(base + "/not_a_dir/audit", c, base + "/var/alerts.jsonl");
  audit::install(s);
  CoreConfig rc = scen::core("open_momentum");
  Session ses(rc, base + "/day", scen::day());
  OrderIntent b;
  b.symbol = "AAA";
  b.side = Side::Buy;
  b.type = OrderType::Limit;
  b.limit = px(10);
  b.qty = 100;
  b.risk_stop = px(9.5);
  CHECK(ses.submit(b, scen::at(10, 0)).ok);
  std::vector<Fill> f = ses.on_bar("AAA", Bar{scen::at(10, 1), px(10), px(10.1), px(9.9), px(10), 1000});
  CHECK_EQ(f.size(), size_t(1));
  CHECK_EQ(ses.held("AAA"), Qty(100));   // traded
  b.symbol = "BBB";
  CHECK(ses.submit(b, scen::at(10, 2)).ok);
  CHECK(s->failures() >= 3);
  CHECK(s->alerted());
  int n = 0;
  for(const J &a : read_jsonl(base + "/var/alerts.jsonl")) n += a.value("key", "") == "audit:write_failed";
  CHECK_EQ(n, 1);   // one alert, not one per event
  CHECK_EQ(read_jsonl(base + "/day/journal.jsonl").size(), size_t(3));   // the journal has everything
  audit::install(nullptr);

  // a writer that holds the day file's lock: the event is dropped within the wait, an alert, no hang
  std::string dir = osa_test::scratch("audit_lock") + "/audit";
  Clock c2;
  auto s2 = chain(dir, c2, dir + "/../alerts.jsonl");
  s2->emit(event(audit::kFill, "a", 1));
  int fd = ::open((dir + "/2026-12-11.jsonl").c_str(), O_RDWR);
  CHECK(fd >= 0 && ::flock(fd, LOCK_EX) == 0);
  auto t0 = std::chrono::steady_clock::now();
  s2->emit(event(audit::kFill, "a", 2));
  long ms = static_cast<long>(std::chrono::duration_cast<std::chrono::milliseconds>(std::chrono::steady_clock::now() - t0).count());
  CHECK(ms < 1000);
  CHECK_EQ(s2->failures(), 1);
  ::flock(fd, LOCK_UN);
  ::close(fd);
  s2->emit(event(audit::kFill, "a", 3));   // writes again; the chain is whole (the dropped event is not in it)
  CHECK_EQ(s2->failures(), 1);
  CHECK(!s2->alerted());
  CHECK(audit::verify_all(dir).ok);
  CHECK_EQ(audit::verify_all(dir).records, 2);
}

TEST_MAIN()
