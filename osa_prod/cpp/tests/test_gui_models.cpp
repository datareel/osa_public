// SPDX-License-Identifier: GPL-3.0-or-later
// The windows' model code with no display (cpp/src/gui/gui_model.h, launcher_config.h): hand-made scratch data
// dirs. A refused settings edit leaves core.json as it was and returns the loader's reason; a valid edit is written
// atomically and the manager's CoreHost picks it up on its next cycle; readers skip a torn last line; missing files
// are "no data", not errors; manual order requests are checked before anything is written.
#include <cmath>
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <functional>

#include "calendar.h"
#include "core_host.h"
#include "gate.h"
#include "gui_model.h"
#include "launcher_config.h"
#include "session.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa;
using namespace osagui;

static void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path, std::ios::binary) << text;
}
#define CHECK_NEAR(a, b, tol) CHECK(std::fabs((a) - (b)) <= (tol))

static std::string get(const std::string &path) {
  std::string t;
  read_text(path, t);
  return t;
}

// A data dir with one SIP core "alpha" (the repo's production core file, renamed)
static std::string make_data(const std::string &name) {
  std::string d = osa_test::scratch("gui_" + name);
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/public/core.json", j);
  j["name"] = "alpha";
  put(d + "/cores/alpha/core.json", j.dump(2) + "\n");
  put(d + "/cores/registry.json", "{\"production\": \"alpha\"}\n");
  return d;
}

static const char *DAY = "2026-12-11";
static Ts at(int minute) {
  cal::Date d;
  cal::parse_date(DAY, d);
  return cal::from_et(d, minute);
}
static J order(int id, const char *sym, const char *side, const char *otype, long long qty, Px limit, Px stop,
               const char *purpose, int minute) {
  return J{{"type", "order"}, {"id", id},         {"symbol", sym},   {"side", side},        {"otype", otype},
           {"qty", qty},      {"limit", limit},   {"stop", stop},    {"purpose", purpose},  {"tag", ""},
           {"risk_stop", 0},  {"placed", at(minute)}, {"time", cal::et_iso(at(minute))}};
}
static J fill(int id, const char *sym, const char *side, long long qty, Px price, const char *purpose, int minute) {
  return J{{"type", "fill"}, {"id", id},       {"symbol", sym}, {"side", side}, {"qty", qty}, {"price", price},
           {"t", at(minute)}, {"purpose", purpose}, {"tag", ""}, {"time", cal::et_iso(at(minute))}};
}
static void journal(const std::string &data, const std::vector<J> &recs, const std::string &tail = "") {
  std::string text;
  for(const J &r : recs) text += r.dump() + "\n";
  put(day_folder(data, "alpha", DAY) + "/journal.jsonl", text + tail);
}

TEST(missing_files_are_no_data) {
  std::string d = osa_test::scratch("gui_empty");
  CHECK(list_cores(d).empty());
  ManagerView m = read_manager(d, at(600));
  CHECK(!m.have);
  CHECK(m.note.find("no manager status") != std::string::npos);
  CHECK(read_alerts(d).empty());
  CHECK(read_manual(d, "nope").empty());
  DayTrades t = read_day_trades(d + "/cores/nope/" + DAY);
  CHECK(t.fills.empty() && !t.note.empty());
  CHECK(read_core_journal(d, "nope", DAY).empty());
  CHECK(read_plan_rows(d, "nope", DAY).empty());
  CsvTable c = read_csv_table(d + "/none.csv");
  CHECK(c.rows.empty() && c.note.find("no file") == 0);
  CHECK(validation_days(d + "/none").empty());
  // a core with only its core.json: a card that says so
  std::string d2 = make_data("cardonly");
  CoreCard card = read_core_card(d2, "alpha", "", read_manager(d2, at(600)));
  CHECK_EQ(card.note, std::string("no trading day yet"));
  CHECK(!card.has_day);
  CHECK(card.enabled);
  CHECK_EQ(card.model, std::string("sip_rules"));
  CHECK(card.config_status.find("no status yet") != std::string::npos);
  CHECK_EQ(list_cores(d2).size(), 1u);
}

TEST(card_and_trades_from_the_journal) {
  std::string d = make_data("card");
  // ABC: bought 100 at 10.00, sold at 10.50 (target); XYZ: bought 50 at 4.00, still held with its stop working
  journal(d, {order(1, "ABC", "BUY", "LIMIT", 100, 100000, 0, "entry", 600), fill(1, "ABC", "BUY", 100, 100000, "entry", 601),
              order(2, "ABC", "SELL", "LIMIT", 100, 105000, 0, "target", 601), fill(2, "ABC", "SELL", 100, 105000, "target", 620),
              order(3, "XYZ", "BUY", "LIMIT", 50, 40000, 0, "entry", 630), fill(3, "XYZ", "BUY", 50, 40000, "entry", 631),
              order(4, "XYZ", "SELL", "STOP", 50, 0, 38000, "stop", 631),
              J{{"type", "refused"}, {"symbol", "QQQ"}, {"side", "BUY"}, {"purpose", "entry"}, {"qty", 10}, {"reason", "over max_shares"},
                {"time", cal::et_iso(at(640))}}});
  CoreCard c = read_core_card(d, "alpha", "", read_manager(d, at(700)));
  CHECK(c.has_day);
  CHECK_EQ(c.day, std::string(DAY));
  CHECK_EQ(c.realized, 50.0);
  CHECK_EQ(c.cash, 25000.0 + 50.0 - 200.0);
  CHECK_EQ(c.round_trips, 1);
  CHECK_EQ(c.wins, 1);
  CHECK_EQ(c.fills, 3);
  CHECK_EQ(c.refusals, 1);
  CHECK_EQ(c.positions.size(), 1u);
  CHECK_EQ(c.positions[0].symbol, std::string("XYZ"));
  CHECK_EQ(c.positions[0].stop, 3.8);
  CHECK_EQ(c.working.size(), 1u);
  CHECK_EQ(c.working[0].purpose, std::string("stop"));
  DayTrades t = read_day_trades(day_folder(d, "alpha", DAY));
  CHECK_EQ(t.fills.size(), 3u);
  CHECK_EQ(t.trips.size(), 2u);
  CHECK_EQ(t.trips[0].pnl, 50.0);
  CHECK_EQ(t.trips[0].exit, std::string("target"));
  CHECK_EQ(t.trips[0].avg_sell, 10.5);
  CHECK(t.trips[1].open);
  // the same realized as the Session's own recovery
  CoreConfig cfg;
  CHECK(load_core(d, "alpha", cfg));
  cal::Date dd;
  cal::parse_date(DAY, dd);
  Session s(cfg, day_folder(d, "alpha", DAY), dd);
  CHECK(s.recover());
  CHECK_EQ(dollars(s.day_state().realized), t.realized);
}

// The trades page against the Session's own recovery of the same journal: the same realized, round trips, wins and
// losses, whatever sides and carries the day holds
static DayTrades same_as_the_session(const std::string &d) {
  DayTrades t = read_day_trades(day_folder(d, "alpha", DAY));
  CoreConfig cfg;
  CHECK(load_core(d, "alpha", cfg));
  cal::Date dd;
  cal::parse_date(DAY, dd);
  Session s(cfg, day_folder(d, "alpha", DAY), dd);
  CHECK(s.recover());
  const DayState &ds = s.day_state();
  CHECK_NEAR(dollars(ds.realized), t.realized, 1e-9);
  int wins = 0, losses = 0;
  size_t closed = 0, held = 0;
  for(const ClosedTrade &c : ds.closed) wins += c.pnl > 0, losses += c.pnl < 0;
  for(const auto &kv : ds.positions) held += kv.second.qty > 0;
  for(const auto &kv : ds.shorts) held += kv.second.qty > 0;
  for(const TripRow &r : t.trips) closed += !r.open;
  CHECK_EQ(closed, ds.closed.size());
  CHECK_EQ(t.trips.size() - closed, held);
  CHECK_EQ(t.wins, wins);
  CHECK_EQ(t.losses, losses);
  CHECK_EQ(t.unmatched, 0);
  return t;
}

TEST(shorts_show_as_positions_and_round_trips) {   // A400
  std::string d = make_data("shorts");
  journal(d, {order(1, "AZI", "SHORT", "LIMIT", 193, 41500, 0, "entry", 577), fill(1, "AZI", "SHORT", 193, 41500, "entry", 577),
              order(2, "AZI", "COVER", "LIMIT", 193, 32400, 0, "target", 577), fill(2, "AZI", "COVER", 193, 32400, "target", 607),
              order(3, "BYND", "SHORT", "LIMIT", 100, 76750, 0, "entry", 608), fill(3, "BYND", "SHORT", 100, 76750, "entry", 608),
              fill(4, "BYND", "COVER", 40, 77750, "stop", 610),
              order(5, "BYND", "COVER", "STOP", 60, 0, 80000, "stop", 610),
              // the same ticker held long and short at once: two trips, never netted
              order(6, "BYND", "BUY", "LIMIT", 10, 76000, 0, "entry", 611), fill(6, "BYND", "BUY", 10, 76000, "entry", 611),
              order(7, "BYND", "SELL", "STOP", 10, 0, 75000, "stop", 611)});
  put(day_folder(d, "alpha", DAY) + "/inputs.jsonl",
      J{{"type", "minute"}, {"m", 612}, {"bars", J::array({J::array({"BYND", at(612), 76000, 76000, 74000, 75000, 1000})})}, {"rows", J::array()}}.dump() + "\n");
  DayTrades t = same_as_the_session(d);
  CHECK_EQ(t.trips.size(), 3u);
  CHECK_EQ(t.trips[0].side, std::string("short"));
  CHECK_EQ(t.trips[0].avg_sell, 4.15);
  CHECK_EQ(t.trips[0].avg_buy, 3.24);
  CHECK_NEAR(t.trips[0].pnl, 193 * 0.91, 1e-9);
  CHECK_NEAR(t.realized, 193 * 0.91 - 40 * 0.10, 1e-9);   // the part covered counts though the trip is open
  CoreCard c = read_core_card(d, "alpha", DAY, read_manager(d, at(620)));
  CHECK_EQ(c.positions.size(), 2u);
  const PositionRow &l = c.positions[0], &s = c.positions[1];
  CHECK(!l.is_short && s.is_short);
  CHECK_EQ(s.state, std::string("short"));
  CHECK_EQ(s.shares, 60LL);
  CHECK_NEAR(s.stop, 8.0, 1e-9);
  CHECK_NEAR(l.stop, 7.5, 1e-9);     // each side its own stop
  CHECK_NEAR(s.last, 7.5, 1e-9);     // A401: the last bar's close
  CHECK_NEAR(s.open_pnl, 60 * 0.175, 1e-9);
  CHECK_NEAR(l.open_pnl, 10 * -0.10, 1e-9);
  // equity: the start cash, what was made, and what is open
  CHECK_NEAR(c.equity, 25000.0 + t.realized + 60 * 0.175 - 1.0, 1e-6);
}

TEST(carried_positions_sold_today_are_round_trips) {   // A400
  std::string d = make_data("carried");
  J in{{"type", "carry_in"}, {"symbol", "XLAB"}, {"qty", 625}, {"cost", 13000000}, {"realized", 50000}, {"last", 20050},
       {"from_day", "2026-12-10"}, {"plan", J{{"stop", 19900}}}, {"time", cal::et_iso(at(240))}};
  J in2{{"type", "carry_in"}, {"symbol", "SPWH"}, {"qty", 416}, {"cost", 11356800}, {"realized", 0}, {"last", 26700},
        {"from_day", "2026-12-10"}, {"time", cal::et_iso(at(240))}};
  journal(d, {in, in2, fill(12, "XLAB", "SELL", 625, 24600, "target", 241)});
  DayTrades t = same_as_the_session(d);
  CHECK_EQ(t.trips.size(), 2u);
  CHECK(t.trips[0].carried);
  CHECK_EQ(t.trips[0].opened, std::string("carried from 2026-12-10"));
  CHECK_NEAR(t.realized, 625 * 2.46 - 1300.0, 1e-9);
  CHECK_NEAR(t.trips[0].pnl, 625 * 2.46 - 1300.0 + 5.0, 1e-9);   // the trip with its part sales of the day before
  CHECK(t.trips[1].open && t.trips[1].carried);
  CHECK_EQ(t.trips[1].symbol, std::string("SPWH"));
}

// a short carried in (12/25) and covered today: a short round trip at its carried sale value, 265 sold at 4.38 and
// covered at 4.70 = -84.80; one still held is listed as a short
TEST(a_carried_short_covered_today_is_a_short_round_trip) {
  std::string d = make_data("carried_short");
  J in{{"type", "carry_in"}, {"symbol", "QZSH"}, {"qty", 265}, {"cost", 43800LL * 265}, {"realized", 0}, {"last", 45050},
       {"from_day", "2026-12-10"}, {"plan", J{{"exit", "next_bar"}}}, {"side", "short"}, {"held", 43800LL * 265 * 5 / 2},
       {"time", cal::et_iso(at(240))}};
  J in2 = in;
  in2["symbol"] = "WAIT";
  journal(d, {in, in2, fill(1, "QZSH", "COVER", 265, 47000, "flatten", 570)});
  DayTrades t = same_as_the_session(d);
  CHECK_EQ(t.trips.size(), 2u);
  CHECK_EQ(t.trips[0].side, std::string("short"));
  CHECK(t.trips[0].carried && !t.trips[0].open);
  CHECK_NEAR(t.realized, -0.32 * 265, 1e-9);
  CHECK(t.trips[1].open && t.trips[1].carried);
  CHECK_EQ(t.trips[1].side, std::string("short"));
}

TEST(a_sale_of_shares_not_held_is_said) {
  std::string d = make_data("unmatched");
  journal(d, {fill(1, "ABC", "SELL", 100, 100000, "exit", 601)});
  DayTrades t = read_day_trades(day_folder(d, "alpha", DAY));
  CHECK_EQ(t.unmatched, 1);
  CHECK(t.note.find("does not hold") != std::string::npos);
}

TEST(last_prices_read_the_end_first_then_the_whole_file) {   // A401
  std::string d = make_data("last");
  auto bar = [&](const char *sym, int m, Px close) {
    return J{{"type", "minute"}, {"m", m}, {"bars", J::array({J::array({sym, at(m), close, close, close, close, 100})})}, {"rows", J::array()}}.dump() + "\n";
  };
  std::string text = bar("OLD", 600, 50000);
  for(int m = 601; m < 700; m++) text += bar("NEW", m, 10000 + m);
  put(day_folder(d, "alpha", DAY) + "/inputs.jsonl", text + "{\"type\":\"minute\",\"bars\":[[\"NEW\"");   // a line being written
  auto a = last_prices(d, "alpha", DAY, {"NEW"}, 500);
  CHECK_NEAR(a["NEW"].price, 1.0699, 1e-9);
  CHECK_EQ(a["NEW"].at, std::string("11:39:00"));
  auto b = last_prices(d, "alpha", DAY, {"NEW", "OLD", "NONE"}, 500);
  CHECK_EQ(b.size(), 2u);
  CHECK_NEAR(b["OLD"].price, 5.0, 1e-9);
  CHECK_NEAR(b["NEW"].price, 1.0699, 1e-9);
}

TEST(halt_and_resume_from_the_window) {   // A403
  std::string d = make_data("halt");
  CHECK(!read_halt(d).on);
  std::string err;
  CHECK(halt_all(d, "test", at(600), err));
  HaltView h = read_halt(d);
  CHECK(h.on && h.line.find("test") != std::string::npos);
  CHECK(!resume_all(d, "resume", at(601), err));   // the word exactly
  CHECK(read_halt(d).on);
  CHECK(resume_all(d, "RESUME", at(602), err));
  CHECK(!read_halt(d).on);
}

TEST(readers_skip_a_torn_last_line) {
  std::string d = make_data("torn");
  journal(d, {order(1, "ABC", "BUY", "LIMIT", 100, 100000, 0, "entry", 600), fill(1, "ABC", "BUY", 100, 100000, "entry", 601)},
          "{\"type\":\"fill\",\"id\":2,\"symbol\":\"ABC\",\"side\":\"SE");
  DayTrades t = read_day_trades(day_folder(d, "alpha", DAY));
  CHECK_EQ(t.fills.size(), 1u);
  CoreCard c = read_core_card(d, "alpha", DAY, read_manager(d, at(700)));
  CHECK(c.note.empty());   // a torn last line is a write in progress, not a bad line
  CHECK_EQ(c.positions.size(), 1u);
  put(d + "/var/alerts.jsonl", "{\"time\":\"2026-12-11T10:00:00\",\"level\":\"warn\",\"key\":\"k\",\"text\":\"one\"}\n{\"time\":\"2026-");
  CHECK_EQ(read_alerts(d).size(), 1u);
  CHECK_EQ(read_core_journal(d, "alpha", DAY).size(), 2u);
}

TEST(refused_settings_edit_leaves_the_file_unchanged) {
  std::string d = make_data("refused");
  std::string path = core_file(d, "alpha"), before = get(path);
  J j = J::parse(before);
  j["settings"]["max_risk_per_trade"] = -5;
  SaveResult s = save_core_text(d, "alpha", j.dump(2), before);
  CHECK(!s.ok);
  CHECK(!s.errors.empty());
  // the loader's own reason
  CoreConfig cfg;
  std::vector<std::string> loader;
  CHECK(!load_core_config(j, cfg, loader));
  CHECK(!loader.empty() && s.errors == loader);
  CHECK_EQ(get(path), before);
  // run_mode live, a credential key, broken JSON, a name that is not the folder: refused, file unchanged
  J live = J::parse(before);
  live["run_mode"] = "live";
  CHECK(!save_core_text(d, "alpha", live.dump(), before).ok);
  J key = J::parse(before);
  key["api_key"] = "x";
  CHECK(!save_core_text(d, "alpha", key.dump(), before).ok);
  SaveResult bad = save_core_text(d, "alpha", "{ not json", before);
  CHECK(!bad.ok && bad.errors[0] == "core.json is not valid JSON");
  J other = J::parse(before);
  other["name"] = "beta";
  SaveResult nm = save_core_text(d, "alpha", other.dump(), before);
  CHECK(!nm.ok && nm.errors[0].find("folder name") != std::string::npos);
  CHECK_EQ(get(path), before);
  // a form value that is not a number never reaches the loader
  std::vector<FormField> f = form_fields(J::parse(before));
  for(FormField &x : f)
    if(x.key == "settings.max_shares") x.value = "lots";
  J out;
  std::vector<std::string> errs;
  CHECK(!apply_form(J::parse(before), f, out, errs));
  CHECK(errs.size() == 1 && errs[0].find("settings.max_shares") == 0);
}

TEST(valid_settings_edit_is_written_atomically_and_picked_up_next_cycle) {
  std::string d = make_data("valid");
  CoreHost host(d, false);
  host.begin_cycle(at(600), "test");
  CHECK_EQ(host.core("alpha")->cfg.trade.max_risk_per_trade, 250.0);
  std::string path = core_file(d, "alpha"), before = get(path);
  std::vector<FormField> f = form_fields(J::parse(before));
  bool found = false;
  for(FormField &x : f) {
    CHECK(x.key != "name");
    if(x.key == "settings.max_risk_per_trade") {
      CHECK(x.kind == FormField::Number);
      x.value = "100";
      found = true;
    }
    if(x.key == "settings.trail_activate_r") x.value = "0.75";
  }
  CHECK(found);
  J out;
  std::vector<std::string> errs;
  CHECK(apply_form(J::parse(before), f, out, errs));
  CHECK(out["settings"]["max_risk_per_trade"].is_number_integer());
  SaveResult s = save_core_text(d, "alpha", out.dump(2), before);
  CHECK(s.ok);
  CoreConfig cfg;
  CHECK(load_core(d, "alpha", cfg));
  CHECK_EQ(cfg.trade.max_risk_per_trade, 100.0);
  CHECK_EQ(cfg.trade.trail_activate_r, 0.75);
  for(const auto &e : fs::directory_iterator(fs::path(d) / "cores" / "alpha"))
    CHECK(e.path().filename().string().find(".tmp.") == std::string::npos);   // no temp file left behind
  // the manager's next cycle: the new value, no restart
  auto ch = host.begin_cycle(at(601), "test");
  CHECK(ch.size() == 1 && ch[0].action == "updated");
  CHECK_EQ(host.core("alpha")->cfg.trade.max_risk_per_trade, 100.0);
  // the editor's copy is old now: a second save from it is refused (reload first)
  SaveResult stale = save_core_text(d, "alpha", before, before);
  CHECK(!stale.ok && stale.errors[0].find("changed on disk") != std::string::npos);
}

TEST(config_status_shows_pending_and_refused) {
  std::string d = make_data("status");
  CoreHost host(d, true);   // writes var/status.json as the manager does
  host.begin_cycle(at(600), "test");
  CoreCard c = read_core_card(d, "alpha", "", read_manager(d, at(600)));
  CHECK(c.config_status.rfind("ok, applied", 0) == 0);
  CHECK(!c.pending && !c.config_bad);
  // Disable: written now, applies on the next cycle
  CHECK(set_core_enabled(d, "alpha", false).ok);
  c = read_core_card(d, "alpha", "", read_manager(d, at(600)));
  CHECK(c.pending);
  CHECK(!c.enabled);
  host.begin_cycle(at(601), "test");
  c = read_core_card(d, "alpha", "", read_manager(d, at(601)));
  CHECK(!c.pending);
  CHECK(!host.core("alpha")->cfg.enabled);
  CHECK(set_core_enabled(d, "alpha", true).ok);
  // a bad file put there by hand: the card says the loader refuses it
  put(core_file(d, "alpha"), "{\"name\": \"alpha\", \"bogus\": 1}\n");
  c = read_core_card(d, "alpha", "", read_manager(d, at(602)));
  CHECK(c.config_bad);
  host.begin_cycle(at(602), "test");
  c = read_core_card(d, "alpha", "", read_manager(d, at(602)));
  CHECK(c.config_bad);
  CHECK(c.config_status.rfind("REFUSED", 0) == 0);
}

TEST(journal_merges_decisions_and_config_by_time) {
  std::string d = make_data("journal");
  journal(d, {fill(1, "ABC", "BUY", 100, 100000, "entry", 601)});
  put(day_folder(d, "alpha", DAY) + "/decisions.jsonl",
      "{\"time\":\"2026-12-11T09:55:00\",\"symbol\":\"ABC\",\"model\":\"sip_rules\",\"result\":\"refused\",\"why\":\"Day_Trade_Score under min_day_trade_score\"}\n"
      "{\"time\":\"2026-12-11T10:05:00\",\"type\":\"memory\",\"symbol\":\"ABC\",\"note\":\"lost twice on this setup\"}\n");
  put(d + "/cores/alpha/var/config_journal.jsonl",
      "{\"type\":\"config\",\"time\":\"2026-12-10T09:00:00\",\"action\":\"started\",\"changes\":[]}\n"
      "{\"type\":\"config\",\"time\":\"2026-12-11T09:50:00\",\"action\":\"updated\",\"changes\":[{\"key\":\"settings.max_risk_per_trade\",\"old\":250,\"new\":100}]}\n");
  std::vector<JournalRow> rows = read_core_journal(d, "alpha", DAY);
  CHECK_EQ(rows.size(), 4u);   // the other day's config record is left out
  CHECK_EQ(rows[0].source, std::string("config"));
  CHECK(rows[0].text.find("settings.max_risk_per_trade 250 -> 100") != std::string::npos);
  CHECK_EQ(rows[1].kind, std::string("refused"));
  CHECK_EQ(rows[2].source, std::string("journal"));
  CHECK(rows[2].text.find("BUY 100 at 10.0000") == 0);
  CHECK_EQ(rows[3].source, std::string("memory"));
}

TEST(plan_rows_with_their_outcome) {
  std::string d = make_data("plan");
  put(day_folder(d, "alpha", DAY) + "/inputs.jsonl",
      J{{"type", "minute"}, {"m", 600}, {"bars", J::array({J::array({"ABC", at(600), 99000, 101000, 98000, 100500, 1000})})},
        {"rows", J::array({J{{"time", at(600) + 30}, {"ticker", "ABC"}, {"buy", 100000}, {"add", 0}, {"stop", 95000}, {"t1", 105000},
                             {"t2", 110000}, {"rr", 2.0}, {"score", 80.5}, {"direction", "Bullish"}, {"entry_style", "Breakout"}},
                           J{{"time", at(600) + 30}, {"ticker", "DEF"}, {"buy", 20000}, {"add", 0}, {"stop", 19000}, {"t1", 22000},
                             {"t2", 23000}, {"rr", nullptr}, {"score", nullptr}, {"direction", "Bearish"}, {"entry_style", ""}}})}}
              .dump() + "\n" +
          J{{"type", "minute"}, {"m", 601}, {"bars", J::array({J::array({"ABC", at(601), 100500, 102000, 100000, 101500, 900})})},
            {"rows", J::array()}}.dump() + "\n");
  put(day_folder(d, "alpha", DAY) + "/decisions.jsonl",
      "{\"time\":\"2026-12-11T10:01:00\",\"symbol\":\"DEF\",\"model\":\"sip_rules\",\"result\":\"refused\",\"why\":\"direction Bearish (longs only)\"}\n");
  journal(d, {fill(1, "ABC", "BUY", 100, 100000, "entry", 601), fill(2, "ABC", "SELL", 100, 105000, "target", 620)});
  std::vector<PlanSeen> p = read_plan_rows(d, "alpha", DAY);
  CHECK_EQ(p.size(), 2u);
  CHECK_EQ(p[0].ticker, std::string("ABC"));
  CHECK_EQ(p[0].buy, 10.0);
  CHECK(p[0].entered);
  CHECK_EQ(p[0].pnl, 50.0);
  CHECK_EQ(p[1].outcome, std::string("refused"));
  CHECK(std::isnan(p[1].score));
  // A400: a short entry counts as entered, with its result
  journal(d, {fill(1, "DEF", "SHORT", 100, 20000, "entry", 601), fill(2, "DEF", "COVER", 100, 19000, "target", 620)});
  p = read_plan_rows(d, "alpha", DAY);
  CHECK(!p[0].entered && p[1].entered);
  CHECK_EQ(p[1].pnl, 10.0);
  CHECK_EQ(last_price(d, "alpha", DAY, "ABC"), 10.15);
  CHECK_EQ(last_price(d, "alpha", DAY, "ZZZ"), 0.0);
}

TEST(osa_report_csv_and_validation_days) {
  std::string osa = osa_test::scratch("gui_osa");
  std::string rep = sip_reports_dir(osa, "");
  CHECK(rep == osa + "/screeners/sip/reports");
  CHECK(sip_reports_dir(osa, "x") == osa + "/cores/x/screeners/sip/reports");
  put(rep + "/sip_daytrade_top10.csv", "DT_Rank,Ticker,Warnings\n1,ABC,\"a, b\"\n2,DEF,\n");
  CsvTable t = read_csv_table(rep + "/sip_daytrade_top10.csv");
  CHECK_EQ(t.rows.size(), 2u);
  CHECK_EQ(t.get(0, "Warnings"), std::string("a, b"));
  CHECK_EQ(t.get(1, "Ticker"), std::string("DEF"));
  CHECK_EQ(t.get(1, "Nope"), std::string(""));
  std::string val = sip_validation_dir(osa, "");
  put(val + "/sip_validation_2026-12-10.csv", "x\n");
  put(val + "/sip_validation_2026-12-11.csv", "x\n");
  put(val + "/sip_validation_2026-12-11_trader.csv", "x\n");
  std::vector<std::string> days = validation_days(val);
  CHECK(days == std::vector<std::string>({"2026-12-11", "2026-12-10"}));
}

// A461: a second look at a day file reads only what was added; a file written again in its place is read from the start
TEST(a461_a_growing_file_is_read_once) {
  std::string d = make_data("grown"), p = d + "/grown.jsonl";
  put(p, "{\"n\":1}\n{\"n\":2}\n");
  CHECK_EQ(grown_jsonl(p).size(), 2u);
  size_t first = grown_jsonl_parsed();
  CHECK_EQ(grown_jsonl(p).size(), 2u);
  CHECK_EQ(grown_jsonl_parsed(), first);   // nothing new: nothing parsed
  put(p, "{\"n\":1}\n{\"n\":2}\n{\"n\":3}\n{\"n\"");   // the last line is still being written
  CHECK_EQ(grown_jsonl(p).size(), 3u);
  put(p, "{\"n\":7}\n{\"n\":8}\n{\"n\":9}\n{\"n\":10}\n");   // another file under the same name, and longer
  const std::vector<J> &v = grown_jsonl(p);
  CHECK(v.size() == 4 && v[0]["n"] == 7 && v[3]["n"] == 10);
  CHECK(grown_jsonl(d + "/none.jsonl").empty());
}

TEST(a485_control_requests) {
  std::string d = make_data("controls");
  auto build = [&](const std::string &action, std::function<void(ManualOrder &)> set) {
    ManualOrder o;
    o.core = "alpha";
    o.action = action;
    set(o);
    J j;
    std::vector<std::string> errs;
    return build_manual_request(d, o, at(600), 1, j, errs) ? j : J();
  };
  auto none = [](ManualOrder &) {};
  CHECK_EQ(build("pause", none).value("session", ""), std::string("all"));
  CHECK(build("pause", [](ManualOrder &o) { o.session = "lunch"; }).is_null());
  CHECK(build("pause", [](ManualOrder &o) { o.symbol = "ABC"; }).is_null());
  CHECK(build("block", none).is_null());
  CHECK_EQ(build("block", [](ManualOrder &o) { o.symbol = "ABC"; }).value("action", ""), std::string("block"));
  CHECK_EQ(build("size", [](ManualOrder &o) { o.percent = 50; }).value("part", 0.0), 0.5);
  CHECK(build("size", [](ManualOrder &o) { o.percent = 150; }).is_null());
  CHECK(build("levels", [](ManualOrder &o) { o.symbol = "ABC"; }).is_null());
  J l = build("levels", [](ManualOrder &o) { o.symbol = "ABC"; o.stop = 9.5; });
  CHECK(l.is_object() && l["stop"] == 9.5 && l["target"].is_null());
  CHECK(read_controls(d, "alpha", at(600)).empty());
  osa::OwnerControls c;
  bool ok = false;
  c.apply("size", "", "", 0.5, ok);
  c.apply("block", "XYZ", "", 0, ok);
  osa::write_owner_controls(d + "/cores/alpha", "", c);
  CHECK(read_controls(d, "alpha", at(600)) == std::vector<std::string>({"blocked: XYZ", "size 50%: every stock"}));
}

TEST(manual_requests_are_checked_before_anything_is_written) {
  std::string d = make_data("manual");
  auto build = [&](ManualOrder o, std::vector<std::string> &errs) {
    J j;
    errs.clear();
    bool ok = build_manual_request(d, o, at(600), 0xbeef, j, errs);
    return ok ? j : J();
  };
  std::vector<std::string> errs;
  ManualOrder b;
  b.core = "alpha";
  b.action = "buy";
  b.symbol = "ABC";
  b.shares = 100;
  b.limit = 10;
  build(b, errs);   // no stop
  CHECK(errs.size() == 1 && errs[0] == "a buy needs a stop");
  b.stop = 10.5;
  build(b, errs);
  CHECK(errs.size() == 1 && errs[0].find("stop must be under the limit") != std::string::npos);
  b.stop = 9.5;
  b.dollars = 500;
  build(b, errs);
  CHECK(errs.size() == 1 && errs[0].find("shares or dollars") != std::string::npos);
  b.dollars = 0;
  ManualOrder u = b;
  u.core = "nope";
  build(u, errs);
  CHECK(!errs.empty() && errs[0].find("unknown core") == 0);
  ManualOrder m = b;
  m.limit = 0;   // marketable with no last price known
  build(m, errs);
  CHECK(errs.size() == 1 && errs[0].find("last price") != std::string::npos);
  m.last = 10.2;
  m.target = 11;
  J mj = build(m, errs);
  CHECK(errs.empty());
  CHECK(mj["limit"].is_null());
  CHECK_EQ(mj["target"].get<double>(), 11.0);
  ManualOrder z = b;
  z.shares = 0;
  build(z, errs);
  CHECK(!errs.empty());
  ManualOrder bad = b;
  bad.symbol = "ab c";
  build(bad, errs);
  CHECK(!errs.empty());
  CHECK(!fs::exists(d + "/cores/alpha/manual"));   // nothing written by a refused request
  // A450: outside 04:00-20:00 ET (25 minutes early is still fresh at 04:00) a day core would only refuse it as stale
  for(int minute : {100, 1199, 1290}) {
    J late;
    errs.clear();
    CHECK(!build_manual_request(d, b, at(minute), 1, late, errs));
    CHECK(errs.size() == 1 && errs[0].find("from 04:00 to 20:00 ET") != std::string::npos);
  }
  for(int minute : {216, 1198}) {
    J ok_j;
    errs.clear();
    CHECK(build_manual_request(d, b, at(minute), 1, ok_j, errs));
  }
  // a good buy
  J j = build(b, errs);
  CHECK(errs.empty());
  CHECK_EQ(j["schema"].get<std::string>(), std::string("manual_order/1"));
  CHECK_EQ(j["id"].get<std::string>(), std::string("20261211T100000-beef"));
  CHECK_EQ(j["created"].get<std::string>(), std::string("2026-12-11T10:00:00"));
  CHECK_EQ(j["shares"].get<long long>(), 100LL);
  CHECK(!j.contains("dollars"));
  CHECK_EQ(j["stop"].get<double>(), 9.5);
  CHECK(j["target"].is_null());
  std::string path, why;
  CHECK(write_manual_request(d, j, path, &why));
  CHECK_EQ(path, d + "/cores/alpha/manual/requests/20261211T100000-beef.json");
  J back;
  CHECK(read_json(path, back) && back == j);
  CHECK(!write_manual_request(d, j, path, &why));   // never over an existing request
  // sell of every share, flatten everything, cancel
  ManualOrder s;
  s.core = "alpha";
  s.action = "sell";
  s.symbol = "ABC";
  J sj = build(s, errs);
  CHECK(errs.empty() && !sj.contains("shares") && sj["limit"].is_null() && !sj.contains("stop"));
  ManualOrder f;
  f.core = "alpha";
  f.action = "flatten";
  J fj = build(f, errs);
  CHECK(errs.empty() && fj["symbol"] == "");
  ManualOrder x = f;
  x.action = "short";
  build(x, errs);
  CHECK(!errs.empty());
  // the manager's answer
  J done = j;
  done["id"] = "20261211T095000-0001";
  done["result"] = J{{"status", "refused"}, {"reason", "over max_risk_per_trade"}, {"at", "2026-12-11T09:51:00"}};
  put(d + "/cores/alpha/manual/done/20261211T095000-0001.json", done.dump());
  put(d + "/cores/alpha/manual/requests/x.json.tmp.123", "{");   // a write in progress: not a request
  std::vector<ManualRow> rows = read_manual(d, "alpha");
  CHECK_EQ(rows.size(), 2u);
  CHECK_EQ(rows[0].status, std::string("pending"));
  CHECK_EQ(rows[1].status, std::string("refused"));
  CHECK_EQ(rows[1].reason, std::string("over max_risk_per_trade"));
  // a core whose file the loader refuses takes no request
  put(core_file(d, "alpha"), "{\"name\": \"alpha\", \"run_mode\": \"paper\"}\n");
  build(b, errs);
  CHECK(!errs.empty() && errs[0].find("refused") != std::string::npos);
}

TEST(manager_view_flags_and_pid) {
  std::string d = osa_test::scratch("gui_mgr");
  put(d + "/var/manager_status.json",
      J{{"time", "2026-12-11T10:00:00"}, {"cores", J::object()}, {"jobs_error", ""},
        {"health", J{{"flags", J::array({"core alpha: every entry refused", "job x: failed 3 runs in a row"})}}}}.dump());
  std::string proc = d + "/proc", cmd = std::string("/x/bin/osa") + '\0' + "manager" + '\0' + "ensure" + '\0';
  put(proc + "/4242/cmdline", cmd);
  put(proc + "/4243/cmdline", std::string("/usr/bin/vim") + '\0' + "manager" + '\0');
  put(d + "/var/manager.pid", "999999999\n");
  ManagerView m = read_manager(d, at(601), proc);
  CHECK(m.have);
  CHECK_EQ(m.age_sec, 60L);
  CHECK_EQ(m.flags.size(), 2u);
  CHECK(!m.running);
  bool warn = false;
  CHECK(manager_line(m, warn).find("NOT running") != std::string::npos && warn);
  put(d + "/var/manager.pid", "4242\n");
  m = read_manager(d, at(601), proc);
  CHECK(m.running && !m.stale && !m.ai_split);
  manager_line(m, warn);
  CHECK(!warn);
  // A402: another program that got the number after a crash is not the manager
  put(d + "/var/manager.pid", "4243\n");
  CHECK(!read_manager(d, at(601), proc).running);
  // A402: alive but silent: said, not "running"
  put(d + "/var/manager.pid", "4242\n");
  m = read_manager(d, at(610), proc);
  CHECK(m.running && m.stale);
  CHECK(manager_line(m, warn).find("NOT ANSWERING") != std::string::npos && warn);
  // A210: the ai group's manager: its own line, its cores and flags merged in
  put(d + "/var/manager_ai.pid", "999999999\n");
  put(d + "/var/manager_ai_status.json",
      J{{"time", "2026-12-11T10:00:30"}, {"group", "ai"}, {"cores", J{{"beta", J{{"day", "2026-12-11"}}}}},
        {"health", J{{"flags", J::array({"core beta: every entry refused"})}}}}.dump());
  m = read_manager(d, at(601), proc);
  CHECK(m.ai_split);
  CHECK(!m.ai_running);
  CHECK_EQ(m.ai_age_sec, 30L);
  CHECK_EQ(m.flags.size(), 3u);
  CHECK(m.status["cores"].contains("beta"));
  put(d + "/var/manager_ai.pid", "4242\n");
  CHECK(read_manager(d, at(601), proc).ai_running);
}

TEST(launcher_config_example_and_hidden_tiles) {
  using namespace osalaunch;
  setenv("OSA_REPO", OSA_BUILD_REPO, 1);
  std::string text;
  CHECK(ReadText(ExampleFile(), text));
  Config c = ParseConfig(text);
  CHECK(c.errors.empty());
  std::set<std::string> names;
  for(const App &a : c.apps) names.insert(a.name);
  CHECK(names.count("OSA Cockpit") && names.count("OSA SIP") && names.count("OSA Manual Trade") && names.count("OSA News"));
  for(const App &a : c.apps) {
    CHECK(!a.added.empty());
    if(a.name == "OSA News") CHECK(a.hide_missing);
  }
  // a tile whose program is not there and hide_missing: not shown
  Config t = ParseConfig("[launcher]\ntitle = T\n[A]\ncommand = /bin/true\n[B]\ncommand = {repo}/osa_prod/cpp/bin/no_such_window\nhide_missing = yes\n"
                         "[C]\ncommand = {repo}/osa_prod/cpp/bin/no_such_window\n");
  CHECK_EQ(t.Title(), std::string("T"));
  std::vector<App> tiles = TileOrder(t.apps);
  CHECK_EQ(tiles.size(), 2u);
  CHECK(tiles[0].name == "A" && tiles[1].name == "C");
  CHECK(!Problem(tiles[1]).empty());
  CHECK_EQ(Argv(t.apps[1].command)[0], std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/bin/no_such_window");
  CHECK_EQ(TileName("OSA Cockpit"), std::string("Cockpit"));
  // the first run writes the configuration from the example
  std::string cfg = osa_test::scratch("gui_launch") + "/osa_launcher.cfg";
  EnsureConfig(cfg, ExampleFile());
  CHECK_EQ(ReadConfig(cfg).apps.size(), c.apps.size());
}

TEST(hold_core_card_from_its_book) {
  std::string d = osa_test::scratch("gui_hold");
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/tam_public/core.json", j);
  j["name"] = "tamx";
  put(d + "/cores/tamx/core.json", j.dump(2));
  CoreCard empty = read_core_card(d, "tamx", "", read_manager(d, at(600)));
  CHECK(empty.hold && !empty.has_day && empty.note == "no hold book yet");
  put(d + "/cores/tamx/hold/status.json",
      "{\"cash\":24000.0,\"equity\":25100.0,\"realized\":12.5,\"unrealized\":100.0,\"last_open\":\"2026-12-11\",\"last_close\":\"2026-12-10\"}");
  put(d + "/cores/tamx/hold/book.json",
      "{\"positions\":{\"p1\":{\"plan\":{\"product\":\"ABC\"},\"open\":true,\"shares\":100,\"cost\":10000000,\"stop\":95000}},"
      "\"orders\":[{\"id\":7,\"symbol\":\"ABC\",\"side\":\"SELL\",\"type\":\"LIMIT\",\"qty\":50,\"limit\":110000,\"stop\":0,\"purpose\":\"target\",\"tag\":\"t1\"}],"
      "\"closed\":[{\"plan_id\":\"p0\",\"symbol\":\"DEF\",\"realized\":125000}]}");
  put(d + "/cores/tamx/hold/journal.jsonl",
      "{\"type\":\"fill\",\"id\":1,\"plan_id\":\"p1\",\"symbol\":\"ABC\",\"side\":\"BUY\",\"qty\":100,\"price\":10.0,\"leg\":\"e\",\"time\":\"2026-12-10T16:40:00\"}\n");
  CoreCard c = read_core_card(d, "tamx", "", read_manager(d, at(600)));
  CHECK(c.hold && c.has_day);
  CHECK_EQ(c.day, std::string("2026-12-10"));
  CHECK_EQ(c.equity, 25100.0);
  CHECK_EQ(c.positions.size(), 1u);
  CHECK_EQ(c.positions[0].symbol, std::string("ABC"));
  CHECK_EQ(c.positions[0].avg, 10.0);
  CHECK_EQ(c.positions[0].stop, 9.5);
  CHECK_EQ(c.working.size(), 1u);
  CHECK_EQ(c.working[0].limit, 11.0);
  CHECK_EQ(c.round_trips, 1);
  CHECK_EQ(c.wins, 1);
  CHECK_EQ(c.fills, 1);
  DayTrades t = read_day_trades(d + "/cores/tamx/hold", true);
  CHECK_EQ(t.fills.size(), 1u);
  CHECK_EQ(t.fills[0].price, 10.0);
  CHECK_EQ(t.fills[0].purpose, std::string("e"));
  CHECK_EQ(read_core_journal(d, "tamx", "hold").size(), 1u);
}

TEST(number_formats) {
  CHECK_EQ(money(1234.5), std::string("1,234.50"));
  CHECK_EQ(money(-12.3), std::string("-12.30"));
  CHECK_EQ(money(-0.001), std::string("0.00"));
  CHECK_EQ(num(NAN, 2), std::string("-"));
}

// The scorecard on a core's card (docs/reports.md): alpha (PROD) with finished days 12/07 +20, 12/08 -10, 12/09 -5,
// 12/10 -5 and 12/11 in progress from its journal (BUY 100 @ 10.00, SELL 100 @ 9.80 = -20). Day -20 red (so far);
// win days 1 of 5 = 20%; week of 12/07: 20 - 10 - 5 - 5 - 20 = -20 red, open (12/11 not finished); red days in a
// row 4 (max 4); gate from var/gate.json (fail, 2 red weeks). A core with no day: "no day to score yet".
// The cockpit's readiness line (docs/readiness.md): no run, a passing run, a failing run that holds PROD
TEST(cockpit_readiness_line) {
  std::string d = make_data("ready");
  Ts now = cal::from_et(cal::Date{2026, 12, 11}, 9 * 60 + 5);
  ReadyView none = read_ready(d, now);
  CHECK(!none.have && none.line.find("no run yet") != std::string::npos);
  J run{{"schema", "ready/1"}, {"day", "2026-12-11"}, {"run", "0900"}, {"ts", now - 300}, {"verdict", "FAIL"}, {"blocks_prod", true},
        {"counts", J{{"pass", 20}, {"warn", 2}, {"fail", 1}, {"skip", 9}}},
        {"checks", J::array({J{{"name", "bars cache"}, {"status", "FAIL"}, {"blocks", true}}})}};
  put(d + "/var/ready/2026-12-11_0900.json", run.dump());
  put(d + "/var/ready/latest.json", run.dump());
  ReadyView v = read_ready(d, now);
  CHECK(v.have && v.blocks_prod && v.verdict == "FAIL");
  CHECK(v.line.find("Readiness: 2026-12-11 09:00 FAIL (20 pass, 2 warn, 1 fail, 9 skip): bars cache") == 0 ||
        v.line.find("Readiness: 2026-12-11 09:00 FAIL (20 pass, 2 warn, 1 fail, 9 skip): bars cache") != std::string::npos);
}

TEST(core_card_scorecard) {
  std::string d = make_data("score");
  auto summary = [&](const char *day, double realized) {
    put(day_folder(d, "alpha", day) + "/summary.json",
        J{{"realized", realized}, {"round_trips", 1}, {"wins", realized > 0 ? 1 : 0}, {"losses", realized < 0 ? 1 : 0}}.dump());
  };
  summary("2026-12-07", 20);
  summary("2026-12-08", -10);
  summary("2026-12-09", -5);
  summary("2026-12-10", -5);
  journal(d, {fill(0, "ABC", "BUY", 100, 100000, "entry", 600), fill(0, "ABC", "SELL", 100, 98000, "stop", 610)});
  osa::GateStatus g;
  g.core = "alpha";
  g.day = "2026-12-10";
  g.status = "fail";
  g.reasons = {"2 red weeks in a row (review this core)"};
  g.red_weeks_in_row = 2;
  CHECK(osa::write_gate(d, g));
  CoreCard c = read_core_card(d, "alpha", "", read_manager(d, at(700)));
  const ScoreView &v = c.score;
  CHECK(v.have);
  CHECK(v.production);
  CHECK_EQ(v.day_net, -20.0);
  CHECK_EQ(v.day_color, std::string("red"));
  CHECK(!v.day_finished);
  CHECK_EQ(v.traded, 5);
  CHECK_EQ(v.green, 1);
  CHECK_EQ(v.win_pct, 20.0);
  CHECK_EQ(v.week, std::string("2026-12-07"));
  CHECK_EQ(v.week_net, -20.0);
  CHECK_EQ(v.week_color, std::string("red"));
  CHECK(!v.week_complete);
  CHECK_EQ(v.red_streak, 4);
  CHECK_EQ(v.longest_red_streak, 4);
  CHECK_EQ(v.gate_status, std::string("fail"));
  std::vector<std::string> l = v.lines();
  CHECK_EQ(l.size(), size_t(4));
  CHECK_EQ(l[0], std::string("day -20.00 red (so far); win 20% 1/5; 10d 20%"));
  CHECK_EQ(l[1], std::string("week of 2026-12-07: -20.00 red (open)"));
  CHECK_EQ(l[2], std::string("red streak 4 days (max 4), 0 weeks"));
  CHECK_EQ(l[3], std::string("PROD gate: FAIL (2026-12-10): 2 red weeks in a row (review this core)"));
  // no day yet: one line and the gate
  ScoreView none = read_core_score(d, "nobody", "2026-12-11");
  CHECK(!none.have);
  CHECK_EQ(none.lines().front(), std::string("score: no day to score yet"));
  CHECK_EQ(none.lines().back(), std::string("gate: not scored yet"));
}

TEST_MAIN()
