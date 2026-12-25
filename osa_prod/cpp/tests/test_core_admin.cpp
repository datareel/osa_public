// SPDX-License-Identifier: GPL-3.0-or-later
// The operator's commands (cpp/src/admin, CHANGELOG A420-A422): status over a hand-made data root, a core made from another
// one, a preset shown then applied, the journal export as a Word file (read back by python3's zipfile) and as packets.
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <chrono>
#include <sstream>
#include <thread>

#include "calendar.h"
#include "core_admin.h"
#include "manual_check.h"
#include "docx.h"
#include "gui_model.h"
#include "json_io.h"
#include "manual_orders.h"
#include "test_main.h"

using namespace osa;
using namespace osa::admin;
namespace fs = std::filesystem;

static const Ts NOW = cal::from_et(cal::Date{2026, 12, 22}, 15 * 60);
static bool has(const std::string &a, const std::string &b) { return a.find(b) != std::string::npos; }
static void put(const std::string &p, const std::string &t) {
  fs::create_directories(fs::path(p).parent_path());
  std::ofstream(p) << t;
}
static J core_of(const std::string &data, const std::string &c) {
  J j;
  read_json(data + "/cores/" + c + "/core.json", j);
  return j;
}
// two SIP cores (one traded on 2026-12-22) and a hold core, from the repo's own core files
static std::string root(const char *name) {
  std::string d = osa_test::scratch(name);
  for(const char *c : {"public", "open_momentum", "fam_public"}) {
    J j;
    CHECK(read_json(std::string(OSA_BUILD_REPO) + "/cores/" + c + "/core.json", j));
    put(d + "/cores/" + c + "/core.json", j.dump(2));
  }
  put(d + "/cores/registry.json", R"({"production": "public"})");
  put(d + "/cores/open_momentum/2026-12-22/journal.jsonl",
      R"({"id":1,"price":100000,"purpose":"entry","qty":100,"side":"BUY","symbol":"AAA","t":1797951600,"tag":"b1","time":"2026-12-22T10:00:00","type":"fill"}
{"id":2,"price":110000,"purpose":"target","qty":100,"side":"SELL","symbol":"AAA","t":1797953400,"tag":"t1","time":"2026-12-22T10:30:00","type":"fill"}
{"id":3,"price":200000,"purpose":"entry","qty":50,"side":"BUY","symbol":"B&B","t":1797955200,"tag":"b1","time":"2026-12-22T11:00:00","type":"fill"}
{"purpose":"entry","qty":5,"reason":"max_open_positions reached","side":"BUY","symbol":"CCC","time":"2026-12-22T11:01:00","type":"refused"}
)");
  put(d + "/cores/open_momentum/2026-12-22/decisions.jsonl", R"({"model":"sip_rules","result":"placed","symbol":"AAA","time":"2026-12-22T09:59:00"})" "\n");
  return d;
}

// one losing long in AAA: in at 10.00 on 10:00, stopped at 9.40 under a 9.60 stop, back at 10.30 half an hour later
TEST(the_loss_review_says_what_happened) {
  std::string d = root("ca_losses");
  const std::string day = d + "/cores/open_momentum/2026-12-22";
  put(day + "/journal.jsonl",
      R"({"id":1,"price":100000,"purpose":"entry","qty":100,"side":"BUY","symbol":"AAA","t":1797951600,"tag":"b1","time":"2026-12-22T10:00:00","type":"fill"}
{"id":2,"stop":96000,"symbol":"AAA","time":"2026-12-22T10:20:00","type":"stop_watch","why":"a gap"}
{"id":2,"price":94000,"purpose":"stop","qty":100,"side":"SELL","symbol":"AAA","t":1797952800,"tag":"s1","time":"2026-12-22T10:20:00","type":"fill"}
{"id":3,"price":10000,"purpose":"entry","qty":10,"side":"BUY","symbol":"WIN","t":1797955200,"tag":"b1","time":"2026-12-22T11:00:00","type":"fill"}
{"id":4,"price":11000,"purpose":"target","qty":10,"side":"SELL","symbol":"WIN","t":1797955800,"tag":"t1","time":"2026-12-22T11:10:00","type":"fill"}
)");
  std::string in;
  const Ts t0 = cal::from_et(cal::Date{2026, 12, 22}, 9 * 60 + 30);
  for(int i = 0; i < 100; i++) {
    double p = i < 30 ? 9.0 + i / 30.0 : i < 50 ? 10.0 - (i - 30) * 0.03 : 9.4 + (i - 50) * 0.03;
    J m{{"type", "minute"}, {"m", 570 + i}, {"rows", J::array()}, {"bars", J::array({J::array({"AAA", t0 + i * 60, px(p), px(p + 0.01), px(p - 0.01), px(p), 1000})})}};
    if(i == 5) m["rows"].push_back(J{{"ticker", "AAA"}, {"time", t0 + 300}, {"buy", px(10)}, {"stop", px(9.6)}, {"t1", px(11)}, {"t2", px(12)}, {"score", 55.0}});
    if(i == 40) m["rows"].push_back(J{{"ticker", "AAA"}, {"time", t0 + 2400}, {"buy", px(8)}, {"stop", px(7)}});   // after the entry: not its plan
    in += m.dump() + "\n";
  }
  put(day + "/inputs.jsonl", in);
  put(d + "/news/items/2026-12-22.jsonl",
      R"({"id":"n1","symbols":["AAA"],"time":"2026-12-22T14:40:00Z","title":"AAA wins a contract","publisher":"Wire","rating":"up"}
{"id":"n2","symbols":["AAA"],"time":"2026-12-22T19:00:00Z","title":"after the exit","publisher":"Wire","rating":"up"}
)");
  put(d + "/reports/losses/notes.jsonl", R"({"id":"2026-12-22|open_momentum|AAA|1000","note":"sold by hand"})" "\n");
  LossOptions o;
  o.data = d;
  o.day = "2026-12-22";
  std::ostringstream out;
  CHECK_EQ(loss_review(o, out), 0);
  CHECK(!fs::exists(d + "/reports/losses/2026-12-22.md"));   // no --write: the screen only
  std::string t = out.str();
  CHECK(has(t, "1 losing round trip(s)") && !has(t, "WIN"));
  o.write = true;
  CHECK_EQ(loss_review(o, out), 0);
  std::vector<J> recs = read_jsonl(d + "/reports/losses/2026-12-22.jsonl");
  CHECK_EQ(recs.size(), size_t(1));
  const J &r = recs[0];
  CHECK_EQ(r["id"].get<std::string>(), std::string("2026-12-22|open_momentum|AAA|1000"));
  CHECK(std::fabs(r["plan"]["stop"].get<double>() - 9.6) < 1e-9);
  CHECK(std::fabs(r["pnl"].get<double>() - -60.0) < 1e-9);
  // the entry sees the 30 minutes before it: high 9.97 + 0.01, low 8.99
  CHECK(std::fabs(r["tech_entry"]["from_low_pct"].get<double>() - 11.23) < 0.006);
  CHECK(!r["tech_entry"].contains("ema9_5m"));               // 6 finished 5 minute candles only
  CHECK(std::fabs(r["after"]["60m"]["up"].get<double>() - (10.88 / 9.4 - 1) * 100) < 0.006);
  CHECK_EQ(r["news"].size(), size_t(1));                      // n2 came after the exit
  std::string why = r["likely_cause"].dump();
  CHECK(has(why, "gap through the stop") && has(why, "stop too tight") && has(why, "news fade"));
  CHECK(!has(why, "oversize"));
  CHECK_EQ(r["note"].get<std::string>(), std::string("sold by hand"));
  o.day = "2026-12-21";
  CHECK_EQ(loss_review(o, out), 0);                          // a day with no loss: an empty page, not an error
  CHECK(fs::exists(d + "/reports/losses/2026-12-21.md"));
}

// a hold core's exit order carries only a leg name: the reason is the book's; a plan never bought is no trade
TEST(a_hold_cores_loss_has_the_plans_own_reason) {
  std::string d = root("ca_hold");
  const std::string h = d + "/cores/fam_public/hold";
  put(h + "/journal.jsonl",
      R"({"id":1,"leg":"e","plan_id":"p1","price":1182500,"qty":21,"shares_after":21,"side":"BUY","symbol":"AAA","time":"2026-12-21T09:45:00","type":"fill"}
{"id":2,"leg":"x","plan_id":"p1","price":1168700,"qty":21,"shares_after":0,"side":"SELL","symbol":"AAA","time":"2026-12-22T09:45:00","type":"fill"}
)");
  put(h + "/book.json",
      R"({"cash":1000000,"closed":[{"closed":"2026-12-22","invested":24832500,"plan_id":"p1","realized":-289800,"reason":"the model ended the plan: Stop hit at 118.41","symbol":"AAA"},
{"closed":"2026-12-22","invested":0,"plan_id":"p2","realized":0,"reason":"buy-by passed","symbol":"BBB"}]})");
  LossOptions o;
  o.data = d;
  o.day = "2026-12-22";
  std::ostringstream out;
  CHECK_EQ(loss_review(o, out), 0);
  CHECK(has(out.str(), "| Stop hit at 118.41 | stop hit"));
  osagui::CoreCard c = osagui::read_core_card(d, "fam_public", "", osagui::ManagerView{});
  CHECK_EQ(c.round_trips, 1);
  CHECK_EQ(c.losses, 1);
}

TEST(status_shows_every_core_and_the_problems) {
  std::string d = root("ca_status");
  std::ostringstream out;
  StatusOptions o;
  o.data = d;
  o.now = NOW;
  CHECK_EQ(status(o, out), 1);   // no manager runs here
  std::string t = out.str();
  CHECK(has(t, "PROBLEM: "));
  CHECK(has(t, "public *") && has(t, "open_momentum") && has(t, "fam_public"));
  CHECK(has(t, "B&B") && has(t, "held"));
  out.str("");
  o.core = "open_momentum";
  o.brief = true;
  status(o, out);
  CHECK(!has(out.str(), "fam_public") && !has(out.str(), "B&B"));
  o.core = "nope";
  CHECK_EQ(status(o, out), 2);
}

TEST(a_new_core_starts_disabled_and_virtual) {
  std::string d = root("ca_create");
  std::ostringstream out;
  CreateOptions o;
  o.data = d;
  o.repo = OSA_BUILD_REPO;
  o.name = "my_test";
  o.from = "public";
  o.now = NOW;
  CHECK_EQ(create(o, out), 0);
  J j = core_of(d, "my_test"), src = core_of(d, "public");
  CHECK_EQ(j["name"].get<std::string>(), std::string("my_test"));
  CHECK(j["enabled"] == false && j["run_mode"] == "virtual" && !j.contains("broker"));
  CHECK(j["settings"] == src["settings"]);
  CHECK(osagui::check_core_text("my_test", j.dump()).ok);
  CHECK_EQ(create(o, out), 1);   // the name is in use
  for(const char *bad : {"", "A", "../x", "1ab", "a b"}) {
    o.name = bad;
    CHECK_EQ(create(o, out), 1);
  }
  o.name = "from_repo";
  o.from = "short_bias";         // not in the data root: the repo's copy
  CHECK_EQ(create(o, out), 0);
  o.name = "no_src";
  o.from = "nope";
  CHECK_EQ(create(o, out), 1);
  CHECK(!fs::exists(d + "/cores/no_src"));
}

TEST(a_preset_is_shown_then_applied) {
  std::string d = root("ca_preset");
  std::ostringstream out;
  PresetOptions o;
  o.data = d;
  o.now = NOW;
  o.core = "public";
  o.preset = "as_public";
  CHECK_EQ(preset_save(o, "the production core's settings", out), 0);
  CHECK_EQ(preset_save(o, "", out), 1);   // never over a saved one
  o.core = "open_momentum";
  std::string before, after;
  read_text(d + "/cores/open_momentum/core.json", before);
  out.str("");
  CHECK_EQ(preset(o, out), 0);
  CHECK(has(out.str(), "would set settings.") && has(out.str(), "add --apply"));
  read_text(d + "/cores/open_momentum/core.json", after);
  CHECK_EQ(after, before);
  o.apply = true;
  CHECK_EQ(preset(o, out), 0);
  J j = core_of(d, "open_momentum"), pub = core_of(d, "public");
  for(auto it = pub["settings"].begin(); it != pub["settings"].end(); ++it) CHECK(j["settings"][it.key()] == it.value());
  CHECK_EQ(j["name"].get<std::string>(), std::string("open_momentum"));   // only the settings blocks
  std::string kept;
  CHECK(read_text(d + "/cores/open_momentum/var/core.json.before_preset_20261222150000", kept));
  CHECK_EQ(kept, before);
  out.str("");
  CHECK_EQ(preset(o, out), 0);
  CHECK(has(out.str(), "0 change(s)"));
  o.core = "public";
  CHECK_EQ(preset(o, out), 1);      // never on the production core
  o.core = "fam_public";
  CHECK_EQ(preset(o, out), 1);      // another model
  o.core = "open_momentum";
  o.preset = "nope";
  CHECK_EQ(preset(o, out), 1);
  put(d + "/etc/core_presets/bad.json", R"({"schema":"core_preset/1","model":"sip_rules","set":{"settings":{"no_such_key":1}}})");
  o.preset = "bad";
  read_text(d + "/cores/open_momentum/core.json", before);
  CHECK_EQ(preset(o, out), 1);      // the loader refuses the result: nothing written
  put(d + "/etc/core_presets/bad2.json", R"({"schema":"core_preset/1","model":"sip_rules","set":{"run_mode":{"x":1}}})");
  o.preset = "bad2";
  CHECK_EQ(preset(o, out), 1);
  read_text(d + "/cores/open_momentum/core.json", after);
  CHECK_EQ(after, before);
}

TEST(the_journal_as_a_word_file_and_as_packets) {
  std::string d = root("ca_export");
  std::ostringstream out;
  ExportOptions o;
  o.data = d;
  o.day = "2026-12-22";
  CHECK_EQ(journal_export(o, out), 0);
  std::string p = d + "/journal_exports/journal_2026-12-22_all.docx";
  CHECK(has(out.str(), "OUTPUT ") && fs::exists(p));
  // a real zip whose document is good XML and holds the trades
  std::string py = "python3 -c \"import sys,zipfile,xml.dom.minidom as m; z=zipfile.ZipFile('" + p +
                   "'); assert z.testzip() is None; [m.parseString(z.read(n)) for n in z.namelist()]; "
                   "t=z.read('word/document.xml').decode(); assert 'B&amp;B' in t and '100.00' in t and 'max_open_positions reached' in t and len(z.namelist())==5\"";
  CHECK_EQ(std::system(py.c_str()), 0);
  o.packets = true;
  CHECK_EQ(journal_export(o, out), 0);
  J k;
  CHECK(read_json(d + "/journal_exports/packets/2026-12-22/open_momentum_AAA_1000.json", k));
  CHECK_EQ(k["pnl"].get<double>(), 100.0);
  CHECK_EQ(k["journal"].size(), size_t(2));
  CHECK_EQ(k["decisions"].size(), size_t(1));
  o.day = "2026-12-21";
  CHECK_EQ(journal_export(o, out), 2);
  o.core = "nope";
  CHECK_EQ(journal_export(o, out), 1);
}

// A443: the old OSA had tickets and "sell everything" on the command line; osa_prod had only the window, one core at a time
// A464: what the ticket says before it goes: NOW's price from the feed and the quotes, a halted stock, a far limit, more
// shares than held; notes only, the request is written all the same. A buy with no limit uses the live price.
TEST(a464_a_ticket_says_what_to_look_at) {
  std::string d = root("ca_notes"), osa = d + "/osa";
  const std::string day = cal::iso(cal::to_et(NOW).date);
  auto bar = [&](const char *s, Ts t, double c) {
    return "{\"k\": \"m\", \"s\": \"" + std::string(s) + "\", \"ts\": " + std::to_string(t) + ", \"o\": 1, \"h\": 1, \"l\": 1, \"c\": " + J(c).dump() + ", \"v\": 5, \"f\": 0}\n";
  };
  put(osa + "/market/feed/" + day + "/bars.jsonl", bar("AAA", NOW - 1200, 9.0) + bar("AAA", NOW - 240, 10.0) + bar("AAAB", NOW - 240, 77.0) + bar("OLD", NOW - 3600, 5.0) + "{\"k\": \"m\", \"s\": \"AAA\"");
  put(osa + "/screeners/sip/quotes/" + day + ".csv", "Time,Ticker,Price,Volume\n" + cal::et_iso(NOW - 1800) + ",AAA,8.0,100\n" + cal::et_iso(NOW - 30) + ",BBB,20.5,100\n");
  osagui::LivePrice a = osagui::live_price(d, osa, "public", "AAA", NOW), b = osagui::live_price(d, osa, "public", "BBB", NOW);
  CHECK_EQ(a.price, 10.0);
  CHECK_EQ(a.source, std::string("price feed"));
  CHECK_EQ(b.price, 20.5);
  CHECK_EQ(b.t, NOW - 30);
  CHECK_EQ(osagui::live_price(d, osa, "public", "ZZZ", NOW).price, 0.0);
  auto halt = [&](const char *s, Ts t, const std::string &resumed) {
    char u[32];
    std::time_t x = static_cast<std::time_t>(t);
    std::strftime(u, sizeof u, "%Y-%m-%dT%H:%M:%SZ", std::gmtime(&x));
    return "{\"id\":\"1\",\"symbols\":[\"" + std::string(s) + "\"],\"time\":\"" + u + "\",\"title\":\"halt\",\"kind\":\"halt\",\"extra\":{\"reason\":\"LUDP\",\"resumed\":\"" + resumed + "\"}}\n";
  };
  std::string iso = cal::et_iso(NOW - 60), back = iso.substr(5, 2) + "/" + iso.substr(8, 2) + "/" + iso.substr(0, 4) + " " + iso.substr(11, 8);
  put(d + "/news/items/" + day + ".jsonl", halt("AAA", NOW - 600, "") + halt("AAA", NOW - 300, back) + halt("BBB", NOW - 300, ""));
  CHECK_EQ(osagui::stock_halted(d, "AAA", NOW), std::string());   // its newest halt ended a minute ago
  CHECK(has(osagui::stock_halted(d, "BBB", NOW), "BBB is halted since"));
  std::ostringstream out;
  OrderOptions o;
  o.data = d;
  o.osa_data = osa;
  o.now = NOW;
  o.action = o.ticket.action = "buy";
  o.ticket.core = "public";
  o.ticket.symbol = "AAA";
  o.ticket.shares = 10;
  o.ticket.stop = 9;   // no limit: the live price stands in
  CHECK_EQ(order(o, out), 0);
  CHECK(!has(out.str(), "from the last price"));
  o.ticket.limit = 13;
  o.ticket.symbol = "AAA";
  CHECK_EQ(order(o, out), 0);
  CHECK(has(out.str(), "30% from the last price 10.00"));
  CHECK(has(out.str(), "more than 5% over the last price"));
  o.action = o.ticket.action = "sell";
  o.ticket.stop = 0;
  o.ticket.symbol = "OLD";
  o.ticket.limit = 5;
  CHECK_EQ(order(o, out), 0);
  CHECK(has(out.str(), "the core holds no OLD"));
  CHECK(has(out.str(), "the last price 5.00 is 55 minutes old"));
  CHECK_EQ(osagui::read_manual(d, "public").size(), size_t(3));   // every one was written
}

TEST(a443_orders_and_the_sale_of_everything_from_the_command_line) {
  std::string d = root("ca_order");
  std::ostringstream out;
  OrderOptions o;
  o.data = d;
  o.now = NOW;
  o.action = o.ticket.action = "sell";
  o.ticket.core = "public";
  o.ticket.symbol = "AAA";
  o.ticket.limit = 12.5;
  CHECK_EQ(order(o, out), 0);
  auto rows = osagui::read_manual(d, "public");
  CHECK_EQ(rows.size(), size_t(1));
  CHECK(rows[0].action == "sell" && rows[0].symbol == "AAA" && rows[0].status == "pending");
  // a buy with no stop: refused, nothing written
  o.action = o.ticket.action = "buy";
  o.ticket.shares = 10;
  CHECK_EQ(order(o, out), 1);
  CHECK(has(out.str(), "a buy needs a stop"));
  CHECK_EQ(osagui::read_manual(d, "public").size(), size_t(1));
  // everything: one flatten for every core, HALT first; a core that cannot take it does not stop the others
  put(d + "/cores/bad/core.json", "{broken");
  OrderOptions all;
  all.data = d;
  all.now = NOW;
  all.action = "flatten-all";
  all.halt = true;
  std::ostringstream o2;
  CHECK_EQ(order(all, o2), 1);
  CHECK(osagui::read_halt(d).on);
  for(const char *c : {"public", "open_momentum", "fam_public"}) {
    size_t n = 0;
    for(const auto &r : osagui::read_manual(d, c)) n += r.action == "flatten" && r.symbol.empty();
    CHECK_EQ(n, size_t(1));
  }
  // the program asks for the word SELL before it writes anything
  setenv("OSA_PROD_DATA", d.c_str(), 1);
  const char *a1[] = {"osa", "order", "flatten-all"};
  CHECK_EQ(main_order(3, const_cast<char **>(a1)), 64);
  const char *a2[] = {"osa", "order", "sell", "public", "aaa", "--shares", "1.5"};
  CHECK_EQ(main_order(7, const_cast<char **>(a2)), 64);
  // the manager's answers: a flat core's "nothing held" is no failure of a sale of everything
  fs::remove_all(d + "/cores/bad");
  fs::remove_all(d + "/cores/open_momentum");
  fs::remove_all(d + "/cores/fam_public");
  all.halt = false;
  all.now = NOW + 60;
  all.wait_sec = 20;
  std::thread manager([&] {
    for(int i = 0; i < 100; i++) {
      for(const std::string &f : manual_request_files(d + "/cores/public")) {
        J q;
        if(read_json(f, q) && q["action"] == "flatten")
          answer_manual_request(d + "/cores/public", f, q, J{{"status", "refused"}, {"reason", "nothing held or working"}});
      }
      std::this_thread::sleep_for(std::chrono::milliseconds(50));
    }
  });
  std::ostringstream o3;
  CHECK_EQ(order(all, o3), 0);
  manager.join();
  CHECK(has(o3.str(), "nothing held"));
}

// A492: on an early close day the after-hours VWAP starts at 13:00
TEST(a492_the_loss_review_on_an_early_close_day) {
  std::string d = root("ca_losses_eve");
  const std::string day = d + "/cores/open_momentum/2026-12-24";
  const cal::Date eve{2026, 12, 24};
  auto fill = [&](int id, const char *side, const char *purpose, int price, int m, const char *at) {
    return J{{"id", id}, {"price", price}, {"purpose", purpose}, {"qty", 100}, {"side", side}, {"symbol", "AAA"},
             {"t", cal::from_et(eve, m)}, {"tag", "x"}, {"time", std::string("2026-12-24T") + at}, {"type", "fill"}}.dump() + "\n";
  };
  put(day + "/journal.jsonl", fill(1, "BUY", "entry", 100000, 810, "13:30:00") + fill(2, "SELL", "stop", 94000, 830, "13:50:00"));
  std::string in;
  for(int m = 720; m < 840; m++) {
    double p = m < 780 ? 20.0 : 10.0;
    in += J{{"type", "minute"}, {"m", m}, {"rows", J::array()},
            {"bars", J::array({J::array({"AAA", cal::from_et(eve, m), px(p), px(p), px(p), px(p), 1000})})}}.dump() + "\n";
  }
  put(day + "/inputs.jsonl", in);
  LossOptions o;
  o.data = d;
  o.day = "2026-12-24";
  o.write = true;
  std::ostringstream out;
  CHECK_EQ(loss_review(o, out), 0);
  std::vector<J> recs = read_jsonl(d + "/reports/losses/2026-12-24.jsonl");
  CHECK_EQ(recs.size(), size_t(1));
  if(recs.size() == 1) CHECK(std::fabs(recs[0]["tech_entry"]["vwap"].get<double>() - 10.0) < 1e-9);
}

TEST_MAIN()
