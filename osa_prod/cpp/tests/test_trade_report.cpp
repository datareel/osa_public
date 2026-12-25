// SPDX-License-Identifier: GPL-3.0-or-later
// The trade report (cpp/src/report/trade_report.h, CHANGELOG A56): the old OSA's schedule over osa_prod's journals, each fill
// sent once through the cursor, nothing twice after a restart (the manager's replay writes the same fills again), the
// first run seeds instead of sending, a failed send keeps the cursor, the closes and their P/L. FakeSender only:
// nothing here sends a push or a mail.
#include <cstdlib>
#include <filesystem>
#include <fstream>
#include <sstream>

#include "calendar.h"
#include "cash_flows.h"
#include "json_io.h"
#include "notify.h"
#include "test_main.h"
#include "trade_report.h"

using namespace osa;
namespace fs = std::filesystem;

static Ts at(int y, int m, int d, int hh, int mm) { return cal::from_et(cal::Date{y, m, d}, hh * 60 + mm); }
static Ts tue(int hh, int mm) { return at(2026, 12, 15, hh, mm); }   // a regular trading day

static J fill(std::uint64_t id, const std::string &sym, const std::string &side, Qty qty, double price, Ts t, const std::string &purpose) {
  return J{{"type", "fill"}, {"id", id}, {"symbol", sym}, {"side", side}, {"qty", qty}, {"price", px(price)},
           {"t", t},         {"purpose", purpose}, {"tag", ""}, {"time", cal::et_iso(t)}};
}
static std::string core(const std::string &prod_root, const std::string &name, const std::string &mode) {
  std::string d = prod_root + "/cores/" + name;
  atomic_write(d + "/core.json", J{{"name", name}, {"run_mode", mode}}.dump() + "\n");
  return d;
}
static int run(const std::string &prod_root, Ts now, FakeSender &s, bool send = true, std::string *out = nullptr, bool force = false) {
  TradeReportOptions o;
  o.prod_data = prod_root;
  o.now = now;
  o.send = send;
  o.force = force;
  std::ostringstream os;
  int rc = run_trade_report(o, s, os);
  if(out) *out = os.str();
  return rc;
}
static size_t pushes(const FakeSender &s) {
  size_t n = 0;
  for(auto &m : s.sent) n += m.kind == "push";
  return n;
}

TEST(schedule_is_old_osas) {
  TradeDecision d = decide_trade_report(tue(4, 0));
  CHECK(d.trading);
  CHECK_EQ(d.slot_key, std::string("2026-12-15 04:00"));
  CHECK_EQ(decide_trade_report(tue(4, 9)).slot, 240);
  CHECK_EQ(decide_trade_report(tue(4, 10)).slot, -1);            // a slot is due for 10 minutes only
  CHECK_EQ(decide_trade_report(tue(8, 45)).slot, 8 * 60 + 45);   // every 15 minutes 08:30-10:30
  CHECK_EQ(decide_trade_report(tue(10, 45)).slot, -1);
  CHECK_EQ(decide_trade_report(tue(16, 0)).window, std::string("the close"));
  CHECK(!decide_trade_report(tue(16, 30)).scheduled_period);
  TradeDecision early = decide_trade_report(at(2026, 11, 27, 13, 0));   // the day after Thanksgiving: close 13:00
  CHECK_EQ(early.close, 780);
  CHECK_EQ(early.slot, 780);
  CHECK_EQ(decide_trade_report(at(2026, 11, 27, 14, 0)).slot, -1);
  CHECK(!decide_trade_report(at(2026, 12, 25, 10, 30)).trading);       // Christmas
  CHECK(!decide_trade_report(at(2026, 12, 19, 10, 30)).trading);       // a Saturday
}

TEST(scheduled_slot_sends_once_with_fills_and_closes) {
  std::string prod_root = osa_test::scratch("tr_slot");
  std::string d = core(prod_root, "alpha", "virtual");
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(1, "ABC", "BUY", 100, 1.00, tue(9, 40), "entry"));
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(2, "ABC", "SELL", 100, 1.10, tue(10, 5), "target"));
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(3, "XYZ", "BUY", 50, 2.00, tue(10, 20), "entry"));
  FakeSender s;
  std::string out;
  CHECK_EQ(run(prod_root, tue(10, 31), s, true, &out), 0);
  CHECK_EQ(s.sent.size(), size_t(2));   // one mail, one push
  CHECK_EQ(s.sent[0].kind, std::string("mail"));
  CHECK(s.sent[0].subject.find("OSA trades 2026-12-15 10:31 ET") == 0);
  const std::string &push = s.sent[1].text;
  CHECK(push.find("OSA 12-15 10:31: alpha VIRTUAL 3 fills, 1 closed 1W/0L, P/L real +$10.00, 1 open") == 0);
  CHECK(push.find("LIVE no trades") != std::string::npos);
  CHECK(s.sent[0].text.find("XYZ     long  50") != std::string::npos);   // the open position at cost
  // the same slot again: nothing
  CHECK_EQ(run(prod_root, tue(10, 35), s), 0);
  CHECK_EQ(s.sent.size(), size_t(2));
  // between slots a fill is not sent on its own (the next slot carries it)
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(4, "XYZ", "SELL", 50, 1.90, tue(10, 50), "stop"));
  CHECK_EQ(run(prod_root, tue(10, 55), s), 0);
  CHECK_EQ(s.sent.size(), size_t(2));
  CHECK_EQ(run(prod_root, tue(11, 0), s), 0);
  CHECK_EQ(pushes(s), size_t(2));
  CHECK(s.sent.back().text.find("4 fills, 2 closed 1W/1L, P/L real +$5.00, 0 open") != std::string::npos);
}

TEST(after_hours_fill_sent_once_and_never_again_after_a_restart) {
  std::string prod_root = osa_test::scratch("tr_after");
  std::string d = core(prod_root, "beta", "paper");
  std::string j = d + "/2026-12-15/journal.jsonl";
  append_jsonl(j, fill(1, "ABC", "BUY", 10, 5.00, tue(9, 45), "entry"));
  FakeSender s;
  CHECK_EQ(run(prod_root, tue(16, 0), s), 0);   // the close slot: the day's fill carried
  CHECK_EQ(pushes(s), size_t(1));
  append_jsonl(j, fill(2, "ABC", "SELL", 10, 5.50, tue(17, 2), "exit"));
  CHECK_EQ(run(prod_root, tue(17, 5), s), 0);   // after hours: a new fill is a trade report
  CHECK_EQ(pushes(s), size_t(2));
  CHECK(s.sent.back().text.find("OSA 12-15 17:05 trade: beta PAPER 2 fills, 1 closed 1W/0L, P/L real +$5.00") == 0);
  CHECK(s.sent[s.sent.size() - 2].text.find("*") != std::string::npos);   // the mail marks the new fill
  CHECK_EQ(run(prod_root, tue(17, 10), s), 0);
  CHECK_EQ(pushes(s), size_t(2));
  // the manager's restart: the day's journal is replayed into a fresh file (the same fills, the same ids and times)
  std::vector<J> recs = read_jsonl(j);
  fs::remove(j);
  for(const auto &r : recs) append_jsonl(j, r);
  CHECK_EQ(run(prod_root, tue(17, 15), s), 0);
  CHECK_EQ(pushes(s), size_t(2));
  // and a restart of the job itself: the cursor is on disk
  FakeSender s2;
  CHECK_EQ(run(prod_root, tue(18, 0), s2), 0);
  CHECK_EQ(s2.sent.size(), size_t(0));
}

TEST(first_run_outside_a_slot_seeds_and_sends_nothing) {
  std::string prod_root = osa_test::scratch("tr_seed");
  std::string d = core(prod_root, "gamma", "virtual");
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(1, "ABC", "BUY", 10, 5.00, tue(9, 45), "entry"));
  FakeSender s;
  std::string out;
  CHECK_EQ(run(prod_root, tue(18, 0), s, true, &out), 0);
  CHECK(out.find("first run") != std::string::npos);
  CHECK_EQ(s.sent.size(), size_t(0));
  CHECK(fs::exists(prod_root + "/var/trade_report/state.json"));
  CHECK_EQ(run(prod_root, tue(18, 5), s), 0);
  CHECK_EQ(s.sent.size(), size_t(0));
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(2, "ABC", "SELL", 10, 4.00, tue(18, 6), "exit"));
  CHECK_EQ(run(prod_root, tue(18, 10), s), 0);
  CHECK_EQ(pushes(s), size_t(1));
  CHECK(s.sent.back().text.find("P/L real -$10.00") != std::string::npos);
}

TEST(dry_run_and_why_send_nothing_and_record_nothing) {
  std::string prod_root = osa_test::scratch("tr_dry");
  std::string d = core(prod_root, "delta", "live");
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(1, "ABC", "BUY", 10, 5.00, tue(9, 45), "entry"));
  FakeSender s;
  std::string out;
  CHECK_EQ(run(prod_root, tue(10, 0), s, false, &out), 0);
  CHECK(out.find("decision: ") == 0);
  CHECK(out.find("push: OSA 12-15 10:00: delta LIVE 1 fill") != std::string::npos);
  CHECK(out.find("LIVE no trades") == std::string::npos);   // a live core is named by itself
  CHECK_EQ(s.sent.size(), size_t(0));
  CHECK(!fs::exists(prod_root + "/var/trade_report/state.json"));
}

TEST(failed_send_keeps_the_cursor_and_alerts) {
  std::string prod_root = osa_test::scratch("tr_fail");
  std::string d = core(prod_root, "eps", "virtual");
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(1, "ABC", "BUY", 10, 5.00, tue(9, 45), "entry"));
  FakeSender bad;
  bad.push_rc = 1;
  bad.mail_rc = 1;
  CHECK_EQ(run(prod_root, tue(10, 0), bad), 1);
  CHECK(!fs::exists(prod_root + "/var/trade_report/state.json"));
  std::string alerts;
  CHECK(read_text(prod_root + "/var/alerts.jsonl", alerts));
  CHECK(alerts.find("\"key\":\"trade_report:not_sent\"") != std::string::npos);
  FakeSender none;
  none.push_rc = 2;
  none.mail_rc = 2;
  CHECK_EQ(run(prod_root, tue(10, 1), none), 2);   // no sender configured
  FakeSender good;
  CHECK_EQ(run(prod_root, tue(10, 2), good), 0);   // the same slot, still due: sent now
  CHECK_EQ(pushes(good), size_t(1));
  FakeSender half;
  half.mail_rc = 1;                          // one sender answered: the report counts as sent
  append_jsonl(d + "/2026-12-15/journal.jsonl", fill(2, "ABC", "SELL", 10, 5.00, tue(10, 10), "exit"));
  CHECK_EQ(run(prod_root, tue(10, 15), half), 0);
  CHECK_EQ(run(prod_root, tue(10, 16), half), 0);
  CHECK_EQ(pushes(half), size_t(1));
}

TEST(hold_journal_and_weekend_trade) {
  std::string prod_root = osa_test::scratch("tr_hold");
  std::string d = core(prod_root, "tam_x", "virtual");
  Ts sat = at(2026, 12, 19, 11, 0);
  append_jsonl(d + "/hold/journal.jsonl", fill(7, "HLD", "BUY", 20, 10.0, tue(20, 30), "entry"));
  FakeSender s;
  CHECK_EQ(run(prod_root, at(2026, 12, 16, 4, 0), s), 0);   // a slot: the hold fill carried
  CHECK_EQ(pushes(s), size_t(1));
  CHECK(s.sent[0].text.find("(VIRTUAL, hold)") != std::string::npos);
  CHECK_EQ(run(prod_root, sat, s), 0);   // weekend, nothing new
  CHECK_EQ(pushes(s), size_t(1));
  append_jsonl(d + "/hold/journal.jsonl", fill(8, "HLD", "SELL", 20, 9.0, sat - 60, "stop"));
  CHECK_EQ(run(prod_root, sat, s), 0);
  CHECK_EQ(pushes(s), size_t(2));
  CHECK(s.sent.back().text.find("OSA 12-19 11:00 trade: tam_x VIRTUAL 1 fill, 1 closed 0W/1L, P/L real -$20.00") == 0);
}

// A160: the hold journal's real format (HoldBook): "price" in dollars as a float, no "t", only "time" in ET. Its fills
// are reported at their real price on their real day (before: price read as 1/10000 dollar, t 0, never reported).
TEST(hold_journal_real_format_is_reported) {
  std::string prod_root = osa_test::scratch("tr_hold_real");
  std::string d = core(prod_root, "tam_y", "virtual");
  append_jsonl(d + "/hold/journal.jsonl", J{{"type", "adopt"}, {"plan_id", "tam-HLD-1"}, {"symbol", "HLD"}, {"time", "2026-12-15T09:40:20"}});
  append_jsonl(d + "/hold/journal.jsonl", J{{"type", "fill"}, {"id", 5}, {"leg", "e"}, {"plan_id", "tam-HLD-1"}, {"symbol", "HLD"},
                                            {"side", "BUY"}, {"qty", 2}, {"price", 1031.0}, {"cash_after", 47938.0},
                                            {"time", cal::et_iso(tue(9, 45))}});
  FakeSender s;
  CHECK_EQ(run(prod_root, at(2026, 12, 16, 4, 0), s), 0);
  CHECK_EQ(pushes(s), size_t(1));
  CHECK(s.sent[0].text.find("(VIRTUAL, hold)") != std::string::npos);
  Ts sat = at(2026, 12, 19, 11, 0);
  append_jsonl(d + "/hold/journal.jsonl", J{{"type", "fill"}, {"id", 6}, {"leg", "x"}, {"plan_id", "tam-HLD-1"}, {"symbol", "HLD"},
                                            {"side", "SELL"}, {"qty", 2}, {"price", 1041.5}, {"time", cal::et_iso(sat - 60)}});
  CHECK_EQ(run(prod_root, sat, s), 0);
  CHECK_EQ(pushes(s), size_t(2));
  CHECK(s.sent.back().text.find("1 fill, 1 closed 1W/0L, P/L real +$21.00") != std::string::npos);
}

// A424: the open positions at the last price the core used, the last days with the total since the start, the account
TEST(open_pnl_last_days_and_account) {
  std::string prod_root = osa_test::scratch("tr_open");
  std::string d = prod_root + "/cores/day_x";
  atomic_write(d + "/core.json", R"({"name":"day_x","run_mode":"virtual","settings":{"virtual_cash":25000}})");
  atomic_write(d + "/2026-12-11/journal.jsonl", "");
  atomic_write(d + "/2026-12-11/summary.json", R"({"realized":-50.0,"round_trips":3,"wins":1,"losses":2})");
  // 12/14 never finished (no summary.json): its journal is replayed
  Ts mon = at(2026, 12, 14, 10, 0);
  append_jsonl(d + "/2026-12-14/journal.jsonl", fill(1, "MMM", "BUY", 10, 5.0, mon, "entry"));
  append_jsonl(d + "/2026-12-14/journal.jsonl", fill(2, "MMM", "SELL", 10, 7.0, mon + 60, "target"));
  std::string j = d + "/2026-12-15/journal.jsonl";
  append_jsonl(j, fill(1, "AAA", "BUY", 10, 5.0, tue(9, 40), "entry"));
  append_jsonl(j, fill(2, "SSS", "SHORT", 10, 8.0, tue(9, 41), "entry"));
  append_jsonl(j, fill(3, "NOB", "BUY", 1, 3.0, tue(9, 42), "entry"));   // no bar of it
  append_jsonl(j, fill(4, "DDD", "BUY", 10, 5.0, tue(9, 43), "entry"));
  append_jsonl(j, fill(5, "DDD", "SELL", 10, 6.0, tue(9, 44), "target"));
  auto minute = [&](Ts t, double a, double s) {
    append_jsonl(d + "/2026-12-15/inputs.jsonl",
                 J{{"type", "minute"}, {"bars", J::array({J::array({"AAA", t, px(a), px(a), px(a), px(a), 100}), J::array({"SSS", t, px(s), px(s), px(s), px(s), 100})})}});
  };
  minute(tue(9, 50), 9.0, 9.0);
  minute(tue(9, 58), 5.5, 7.0);   // the newest counts: +5 long, +10 short
  FakeSender s;
  std::string out;
  CHECK_EQ(run(prod_root, tue(10, 0), s, false, &out), 0);
  auto has = [&](const char *t) { return out.find(t) != std::string::npos; };
  CHECK(has("P/L real +$10.00, 3 open (+$15.00, 1 without a price)"));
  CHECK(has("P/L of the open positions +$15.00 (1 without a price); today's closed plus open +$25.00"));
  CHECK(has("5.50      +$5.00      09:58:00"));
  CHECK(has("2026-12-11  3       1     -$50.00     -$50.00"));
  CHECK(has("2026-12-14  1       1     +$20.00     -$30.00"));
  CHECK(has("2026-12-15  1       1     +$10.00     -$20.00"));
  CHECK(has("Since 2026-12-11: 5 closed, 3 wins, net -$20.00"));
  CHECK(has("Account: start $25,000.00, closed trades -$20.00, open positions +$15.00, now $24,995.00"));
  // a hold core: its book's marks, each day's closes from its one journal
  std::string h = prod_root + "/cores/tam_z";
  atomic_write(h + "/core.json", R"({"name":"tam_z","hold":{"virtual_cash":50000}})");
  append_jsonl(h + "/hold/journal.jsonl", fill(1, "HLD", "BUY", 20, 10.0, mon, "entry"));
  append_jsonl(h + "/hold/journal.jsonl", fill(2, "HLD", "SELL", 5, 12.0, tue(9, 45), "target"));
  atomic_write(h + "/hold/book.json", R"({"last_close":"2026-12-14","marks":{"HLD":110000}})");
  CHECK_EQ(run(prod_root, tue(10, 0), s, false, &out), 0);
  CHECK(has("tam_z VIRTUAL 1 fill, 0 closed, P/L real +$10.00, 1 open (+$15.00)"));
  CHECK(has("12-14 close"));
  CHECK(has("now $50,025.00"));
}

TEST(notify_config_is_strict) {
  std::string prod_root = osa_test::scratch("tr_notify");
  CHECK(!load_notify(prod_root).configured);
  atomic_write(prod_root + "/etc/notify.json", "{\"schema\": \"notify/1\", \"push\": [\"/bin/true\"], \"user_key\": \"x\"}\n");
  NotifyConfig c = load_notify(prod_root);
  CHECK(!c.configured);
  CHECK(c.error.find("keys never go in a file") != std::string::npos);
  atomic_write(prod_root + "/etc/notify.json", "{\"schema\": \"notify/1\", \"push\": [\"relative.sh\"]}\n");
  CHECK(!load_notify(prod_root).configured);
  atomic_write(prod_root + "/etc/notify.json", "{\"schema\": \"notify/1\", \"push\": [\"/bin/cat\"], \"trade_report\": false}\n");
  c = load_notify(prod_root);
  CHECK(c.configured);
  CHECK(!c.trade_report);
  // the command sender: the text on stdin, the exit code back (a local program, no network)
  std::string rec = prod_root + "/got.txt";
  CHECK_EQ(run_with_stdin({"/bin/sh", "-c", "cat > " + rec}, "hello\n", {}, 10), 0);
  std::string t;
  CHECK(read_text(rec, t));
  CHECK_EQ(t, std::string("hello\n"));
  CHECK_EQ(run_with_stdin({"/bin/false"}, "", {}, 10), 1);
  NotifyConfig empty;
  CommandSender cs(empty);
  CHECK_EQ(cs.push("x"), 2);   // not configured
  CHECK_EQ(cs.mail("s", "b"), 2);
}

// A132 / A133 over a real carried day (fixtures/carry_2026-12-16, an AI core's 12/16 journal): the day's book starts
// with the 6 positions carried in, so CBRS's sell closes against its carried cost (+174.80, not a $0.00 close of
// shares the book did not hold) and the carried positions still held are listed open; the P/L matches the trader's
// summary.json (realized 211.80, 2 wins, 1 loss). A $0.00 round trip is neither a win nor a loss.
TEST(carried_positions_and_zero_trades) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A short carried past its day end (12/25): listed open as a short the next morning before the day folder exists, and
// covered in the next session it closes against its carried sale value: 265 x (4.38 - 4.70) = -84.80
TEST(carried_short_is_a_short_in_the_report) {
  std::string prod_root = osa_test::scratch("tr_carry_short");
  std::string d = core(prod_root, "shorty", "virtual"), out;
  J rec{{"symbol", "QZSH"}, {"qty", 265}, {"cost", px(4.38) * 265}, {"realized", 0}, {"last", px(4.505)}, {"from_day", "2026-12-16"},
        {"plan", J{{"exit", "next_bar"}}}, {"side", "short"}, {"held", px(4.38) * 265 * 5 / 2}};
  J co = rec, ci = rec;
  co["type"] = "carry_out";
  co["time"] = "2026-12-16T20:00:00";
  ci["type"] = "carry_in";
  ci["time"] = "2026-12-17T04:00:00";
  append_jsonl(d + "/2026-12-16/journal.jsonl", fill(1, "QZSH", "SHORT", 265, 4.38, at(2026, 12, 16, 12, 30), "entry"));
  append_jsonl(d + "/2026-12-16/journal.jsonl", co);
  append_jsonl(d + "/2026-12-16/journal.jsonl", J{{"type", "snapshot"}, {"positions", J::object()}, {"time", "2026-12-16T20:00:00"}});
  FakeSender s;
  CHECK_EQ(run(prod_root, at(2026, 12, 17, 4, 0), s, false, &out), 0);
  CHECK(out.find("shorty VIRTUAL 0 fills, 0 closed, P/L real $0.00, 1 open") != std::string::npos);
  CHECK(out.find("QZSH    short 265") != std::string::npos);
  append_jsonl(d + "/2026-12-17/journal.jsonl", ci);
  append_jsonl(d + "/2026-12-17/journal.jsonl", fill(1, "QZSH", "COVER", 265, 4.70, at(2026, 12, 17, 9, 30), "flatten"));
  FakeSender s2;
  CHECK_EQ(run(prod_root, at(2026, 12, 17, 10, 0), s2, false, &out, true), 0);
  CHECK(out.find("shorty VIRTUAL 1 fill, 1 closed 0W/1L, P/L real -$84.80, 0 open") != std::string::npos);
  CHECK(out.find("QZSH    short -$84.80") != std::string::npos);
}

// The deposits record (cores/<core>/etc/cash_flows.json), on a copy of the live public core (core.json with
// virtual_cash 82,500 and its journals of 12/21-12/23): the account line says 25,000 put in at the start and 57,500
// deposited on 12/23, so the 57,500 is never read as profit; without the record the line is as before. The helper
// the website export calls: the start on a day before the deposit is 25,000, from it 82,500.
TEST(cash_flows_deposit_on_the_live_public_core) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
