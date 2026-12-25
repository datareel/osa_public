// SPDX-License-Identifier: GPL-3.0-or-later
// test_ledger_export: the old OSA's trade ledgers written from osa_prod's journals (ledger_export.h, file contract 39).
// The recorded days (fixtures/public_2026-12-11, short_bias_2026-12-11, open_momentum_2026-12-11) are replayed, their
// journals turned into ledger lines, and the lines read back the two ways the ledger is read today:
//   OTT's `ott compare` (cpp/ott_review/compare.cpp OrderLog::line + price_realized, the fields it reads copied
//   below: placed intent.client_order_id / ticker / side; status client_order_id / filled_qty (cumulative) /
//   filled_price; BUY / COVER / BUY_TO_COVER add shares)
//   osa_prod's the old OSA baseline (trade_memory.h old_osa_round_trips: FILLED status lines, SHORT / BUY on _short)
// Both must give the journal's realized P&L, and the lines must have the old OSA's keys in the old OSA's order.
#include <cmath>
#include <filesystem>
#include <sstream>

#include "ledger_export.h"
#include "scenario.h"
#include "test_main.h"
#include "trade_memory.h"

using namespace osa;
namespace fs = std::filesystem;

namespace {

// ---- compare.cpp's reader (OTT cpp/ott_review/compare.cpp:190-240 and price_realized), copied as it reads
struct CFill {
  std::string symbol;
  double qty = 0, price = 0, realized = 0;
};
struct COrd {
  std::string symbol, side;
  double cum = 0, avg = 0;
};
double ott_compare_net(const std::string &text) {
  std::map<std::string, COrd> orders;
  std::vector<CFill> fills;
  std::istringstream in(text);
  std::string line;
  while(std::getline(in, line)) {
    J j = J::parse(line);
    std::string ev = j.value("event", "");
    if(ev == "placed") {
      const J &it = j["intent"];
      std::string id = it.value("client_order_id", "");
      if(id.empty()) continue;
      orders[id].symbol = it.value("ticker", "");
      orders[id].side = it.value("side", "");
    } else if(ev == "status") {
      auto it = orders.find(j.value("client_order_id", ""));
      if(it == orders.end()) continue;
      COrd &o = it->second;
      double cum = j["filled_qty"].is_number() ? j["filled_qty"].get<double>() : 0;
      double avg = j["filled_price"].is_number() ? j["filled_price"].get<double>() : 0;
      if(cum <= o.cum + 1e-12 || !(avg > 0)) continue;
      double dq = cum - o.cum, px = (cum * avg - o.cum * o.avg) / dq;
      std::string s = o.side;
      fills.push_back({o.symbol, s == "BUY" || s == "COVER" || s == "BUY_TO_COVER" ? dq : -dq, px > 0 ? px : avg, 0});
      o.cum = cum;
      o.avg = avg;
    }
  }
  struct P {
    double pos = 0, avg = 0;
  };
  std::map<std::string, P> book;
  double net = 0;
  for(CFill &f : fills) {
    P &p = book[f.symbol];
    double q = f.qty;
    if(std::fabs(p.pos) > 1e-9 && (p.pos > 0) != (q > 0)) {
      double n = std::min(std::fabs(q), std::fabs(p.pos));
      net += (f.price - p.avg) * n * (p.pos > 0 ? 1 : -1);
      p.pos += q > 0 ? n : -n;
      q += q > 0 ? -n : n;
      if(std::fabs(p.pos) < 1e-9) p.pos = 0, p.avg = 0;
    }
    if(std::fabs(q) > 1e-9) {
      double was = std::fabs(p.pos);
      p.avg = (p.avg * was + f.price * std::fabs(q)) / (was + std::fabs(q));
      p.pos += q;
    }
  }
  return net;
}

std::vector<std::string> keys_of(const std::string &line) {
  nlohmann::ordered_json j = nlohmann::ordered_json::parse(line);
  std::vector<std::string> k;
  for(auto it = j.begin(); it != j.end(); ++it) {
    k.push_back(it.key());
    if(it.value().is_object())
      for(auto i2 = it.value().begin(); i2 != it.value().end(); ++i2) k.push_back(it.key() + "." + i2.key());
  }
  return k;
}

struct Day {
  DaySummary sum;
  std::string folder;
};
Day replay(const std::string &core, const std::string &day_s) {
  std::string fx = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/" + core + "_" + day_s;
  CoreConfig cfg = scen::core(core);
  cal::Date day;
  cal::parse_date(day_s, day);
  Day d;
  d.folder = osa_test::scratch("ledger_" + core);
  FixtureSource src(fx);
  d.sum = run_day(cfg, src, day, d.folder, std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/prompts");
  return d;
}

void check_day(const std::string &core, bool expect_short) {
  Day d = replay(core, "2026-12-11");
  std::string root = osa_test::scratch("ledger_root_" + core), why;
  CHECK(write_ledger(d.folder + "/journal.jsonl", root, "cores/" + core + "/trading/webull/virtual", "2026-12-11", &why));
  std::string dir = root + "/cores/" + core + "/trading/webull/virtual/", main, shorts;
  read_text(dir + "2026-12-11.jsonl", main);
  read_text(dir + "2026-12-11_short.jsonl", shorts);
  CHECK(expect_short ? !shorts.empty() : !main.empty());
  double want = static_cast<double>(d.sum.realized) / PX_SCALE;
  double ott = ott_compare_net(main) + ott_compare_net(shorts);
  double base = 0;
  int trips = 0;
  for(const std::string f : {"2026-12-11.jsonl", "2026-12-11_short.jsonl"})
    if(fs::exists(dir + f))
      for(const TradeRecord &r : old_osa_round_trips(dir + f, core, "", "2026-12-11")) base += r.pnl, trips++;
  std::cerr << core << ": journal realized " << want << ", ott compare " << ott << ", the old OSA baseline " << base << " (" << trips
            << " round trips, osa_prod " << d.sum.round_trips << ")\n";
  CHECK(std::fabs(ott - want) < 0.01);
  CHECK(std::fabs(base - want) < 0.01);
  CHECK(d.sum.round_trips > 0);
  // unchanged journal: the files are not rewritten
  auto t0 = fs::last_write_time(dir + (expect_short ? "2026-12-11_short.jsonl" : "2026-12-11.jsonl"));
  CHECK(write_ledger(d.folder + "/journal.jsonl", root, "cores/" + core + "/trading/webull/virtual", "2026-12-11", &why));
  CHECK(fs::last_write_time(dir + (expect_short ? "2026-12-11_short.jsonl" : "2026-12-11.jsonl")) == t0);
}

}  // namespace

TEST(public_day_reads_the_same_in_ott_compare_and_the_baseline) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(short_bias_day_goes_to_the_short_ledger) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}
TEST(open_momentum_day) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(lines_have_old_osas_keys_in_order) {
  // two lines of the old OSA's own virtual ledger (cores/open_momentum, 12/14) and one of its short ledger
  const std::string placed =
      R"({"time": "2026-12-14T09:35:11", "event": "placed", "intent": {"ticker": "XLAB", "leg": "b1", "side": "BUY", "order_type": "LIMIT", "quantity": 367, "client_order_id": "osa61214XLABb1", "limit_price": 2.72, "stop_price": null, "combo_type": "NORMAL", "combo_id": "", "purpose": "entry", "session": "CORE"}, "order_id": "VIRT-osa61214XLABb1"})";
  const std::string status =
      R"({"time": "2026-12-14T09:45:03", "event": "status", "client_order_id": "osa61214XLABb1", "ticker": "XLAB", "status": "FILLED", "filled_qty": 367.0, "filled_price": 2.7, "order_id": "VIRT-osa61214XLABb1"})";
  const std::string sstatus =
      R"({"time": "2026-12-14T09:45:22", "event": "status", "client_order_id": "osa61214WULFsb1", "ticker": "WULF", "side": "short", "status": "FILLED", "filled_qty": 352.0, "filled_price": 9.51, "order_id": "VIRT-osa61214WULFsb1"})";
  std::vector<J> journal = {
      J{{"type", "order"}, {"id", 7}, {"symbol", "XLAB"}, {"side", "BUY"}, {"otype", "LIMIT"}, {"qty", 367}, {"limit", 27200}, {"stop", 0},
        {"purpose", "entry"}, {"tag", "t"}, {"risk_stop", 25000}, {"placed", 1}, {"time", "2026-12-14T09:35:11"}},
      J{{"type", "fill"}, {"id", 7}, {"symbol", "XLAB"}, {"side", "BUY"}, {"qty", 367}, {"price", 27000}, {"t", 1},
        {"purpose", "entry"}, {"tag", "t"}, {"time", "2026-12-14T09:45:03"}},
      J{{"type", "order"}, {"id", 9}, {"symbol", "WULF"}, {"side", "SHORT"}, {"otype", "LIMIT"}, {"qty", 352}, {"limit", 95100}, {"stop", 0},
        {"purpose", "entry"}, {"tag", "t"}, {"risk_stop", 0}, {"placed", 1}, {"time", "2026-12-14T09:36:31"}},
      J{{"type", "fill"}, {"id", 9}, {"symbol", "WULF"}, {"side", "SHORT"}, {"qty", 352}, {"price", 95100}, {"t", 1},
        {"purpose", "entry"}, {"tag", "t"}, {"time", "2026-12-14T09:45:22"}}};
  LedgerText t = ledger_from_journal(journal, "2026-12-14");
  std::istringstream m(t.main), s(t.shorts);
  std::string l1, l2, l3, l4;
  std::getline(m, l1);
  std::getline(m, l2);
  std::getline(s, l3);
  std::getline(s, l4);
  CHECK(keys_of(l1) == keys_of(placed));
  CHECK(keys_of(l2) == keys_of(status));
  CHECK(keys_of(l4) == keys_of(sstatus));
  CHECK(l2.find("\"filled_qty\": 367.0, \"filled_price\": 2.7") != std::string::npos);   // Python's text
  CHECK(l3.find("\"side\": \"SHORT\"") != std::string::npos && l3.find("\"side\": \"short\"}") != std::string::npos);
  CHECK_EQ(t.placed, 2);
  CHECK_EQ(t.status, 2);
}

TEST(one_writer_per_old_osa_folder) {
  std::map<std::string, CoreConfig> cores;
  for(const char *n : {"public", "public_simple", "private_rules", "private_rules_simple", "short_bias", "short_bias_simple", "open_momentum",
                       "open_momentum_simple", "ai_trader", "tam_public", "fam_private"})
    cores[n] = scen::core(n);
  std::vector<std::string> notes;
  auto f = ledger_folders(cores, "public", notes);
  CHECK_EQ(f["public"], std::string("trading/webull/paper"));
  CHECK_EQ(f["short_bias"], std::string("cores/short_bias/trading/webull/virtual"));
  CHECK_EQ(f["open_momentum"], std::string("cores/open_momentum/trading/webull/virtual"));
  CHECK(!f.count("private_rules") && !f.count("ai_trader"));   // the shipped stubs name no the old OSA core
  CHECK_EQ(f.size(), static_cast<size_t>(3));   // the _simple twins and the hold cores write none
  CHECK(notes.size() >= 4);
}

TEST_MAIN()
