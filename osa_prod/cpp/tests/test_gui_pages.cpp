// SPDX-License-Identifier: GPL-3.0-or-later
// The cockpit's Hold, Picks, Report, System and Memory pages and the news window, their model code with no display
// (cpp/src/gui/gui_model_pages.h) on hand-made scratch data dirs: missing files are notes, not errors; each page
// reads its file through the module that owns it; the picks page writes exactly what `osa_services lists picks` writes;
// the news tail reads only what was appended, waits for a torn last line and marks the hot list's items.
#include <algorithm>
#include <cstdlib>
#include <filesystem>
#include <fstream>

#include "ai_memory.h"
#include "audit_chain.h"
#include "calendar.h"
#include "gui_model.h"
#include "gui_model_pages.h"
#include "hold_plans.h"
#include "news_item.h"
#include "picks.h"
#include "test_main.h"

namespace fs = std::filesystem;
using namespace osa;
using namespace osagui;

static void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path, std::ios::binary) << text;
}
static void append(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path, std::ios::binary | std::ios::app) << text;
}
static const char *DAY = "2026-12-11";
static Ts at(int minute) {
  cal::Date d;
  cal::parse_date(DAY, d);
  return cal::from_et(d, minute);
}
static std::string core_from(const std::string &d, const char *repo_core, const char *name) {
  J j;
  read_json(std::string(OSA_BUILD_REPO) + "/cores/" + repo_core + "/core.json", j);
  j["name"] = name;
  put(d + "/cores/" + name + "/core.json", j.dump(2) + "\n");
  return name;
}

TEST(every_page_on_an_empty_data_dir_is_a_note) {
  std::string d = osa_test::scratch("pages_empty"), osa = d + "/osa";
  Ts now = at(600);
  CHECK(hold_cores(d).empty());
  HoldView h = read_hold(d, osa, "nothing");
  CHECK(!h.have);
  CHECK_EQ(h.positions.rows.size(), 1u);
  InfoTable p = read_picks(d, now);
  CHECK_EQ(p.rows.size(), 1u);
  CHECK(p.note.find("0 active") == 0);
  CHECK(report_days(d).empty());
  ReportView r = read_report(d, "");
  CHECK(!r.have && r.head.find("no daily report") == 0);
  CHECK(read_readiness(d, now).rows[0][2].find("no readiness run") == 0);
  CHECK(!read_services(d).rows.empty());   // the configured services, none with a status yet
  CHECK(read_alert_table(d).rows[0][3] == "no alerts");
  CHECK(audit_day_list(d).empty());
  CHECK(audit_verify(d).find("no audit files") == 0);
  CHECK(memory_cores(d).empty());
  CHECK(read_memory_versions(d, "x").note.find("no AI memory") == 0);
  NewsTail t;
  t.open(d, osa, DAY);
  CHECK(!t.refresh() && t.items().empty() && t.source().empty());
  CHECK(news_days(d, osa).empty());
  CHECK(read_news_sources(d, now).note.find("no check yet") != std::string::npos);
  // nothing was written by any reader
  int files = 0;
  for(auto it = fs::recursive_directory_iterator(d); it != fs::recursive_directory_iterator(); ++it) files += it->is_regular_file();
  CHECK_EQ(files, 0);
}

TEST(hold_page_book_plans_and_daily_fallback) {
  std::string d = osa_test::scratch("pages_hold"), osa = d + "/osa";
  core_from(d, "tam_public", "tamx");
  core_from(d, "public", "alpha");
  std::vector<std::string> hc = hold_cores(d);
  CHECK(hc.size() == 1 && hc[0] == "tamx");
  // the plan book the core reads (the old OSA's format, written by the hold plan code's own writer)
  HoldPlan pl;
  pl.id = "tam-ABC-1";
  pl.model = "tam";
  pl.symbol = "ABC";
  pl.issued = at(500);
  pl.entry_by = at(500) + 5 * 86400;
  pl.max_hold = at(500) + 20 * 86400;
  pl.entry_high = 100000;
  pl.stop = 95000;
  pl.targets = {HoldTarget{110000, 0.5}, HoldTarget{120000, 1.0}};
  pl.adds = {HoldAdd{97000, 0.25}, HoldAdd{96000, 0.25}};   // the average-down levels (TAM / FAM average down)
  pl.status = "OPEN";
  pl.score = 77;
  HoldPlan p2 = pl;
  p2.id = "tam-DEF-1";
  p2.symbol = "DEF";
  J pb{{"active", {{"ABC", hold_plan_json(pl)}, {"DEF", hold_plan_json(p2)}}}, {"closed", J::array()}, {"cooldown", J::object()}};
  put(osa + "/screeners/tam/reports/tam_plans.json", pb.dump(1));
  put(d + "/cores/tamx/hold/status.json",
      "{\"cash\":24000.0,\"equity\":25100.0,\"realized\":12.5,\"unrealized\":100.0,\"last_open\":\"2026-12-11\",\"last_close\":\"2026-12-10\","
      "\"daily_fallback_day\":\"2026-12-10\",\"daily_fallback_count\":1,\"daily_fallback\":[\"ABC\"]}");
  J pos{{"plan", hold_plan_json(pl)}, {"open", true}, {"shares", 100}, {"cost", 10000000}, {"stop", 95000},
        {"adopted", "2026-12-09"}, {"filled", J::array({"e", "t1"})}, {"exiting", ""}};
  J book{{"positions", {{"tam-ABC-1", pos}}},
         {"orders", J::array({J{{"id", 7}, {"plan_id", "tam-ABC-1"}, {"symbol", "ABC"}, {"side", "SELL"}, {"type", "LIMIT"}, {"qty", 50},
                                {"limit", 120000}, {"stop", 0}, {"purpose", "target"}}})},
         {"closed", J::array({J{{"plan_id", "tam-XYZ-0"}, {"symbol", "XYZ"}, {"adopted", "2026-12-01"}, {"closed", "2026-12-05"},
                                {"reason", "target"}, {"invested", 50000000}, {"realized", 2500000}}})}};
  put(d + "/cores/tamx/hold/book.json", book.dump(1));
  HoldView h = read_hold(d, osa, "tamx");
  CHECK(h.have);
  CHECK(h.head.find("equity 25,100.00") != std::string::npos);
  CHECK_EQ(h.fallback, std::string("daily fallback 2026-12-10: ABC (no 5-minute bars: the daily rule)"));
  CHECK_EQ(h.positions.rows.size(), 1u);
  CHECK_EQ(h.positions.rows[0][1], std::string("ABC"));
  CHECK_EQ(h.positions.rows[0][4], std::string("10.0000"));   // avg
  CHECK_EQ(h.positions.rows[0][5], std::string("9.50"));      // stop
  CHECK_EQ(h.positions.rows[0][6], std::string("11.00 12.00"));
  CHECK_EQ(h.positions.rows[0][7], std::string("e t1"));
  CHECK_EQ(h.positions.rows[0][10], std::string("9.70 9.60"));   // the Average down column
  CHECK_EQ(h.positions.cols.back().first, std::string("<Average down"));
  CHECK_EQ(h.orders.rows[0][5], std::string("12.00"));
  CHECK_EQ(h.closed.rows[0][6], std::string("250.00"));
  CHECK_EQ(h.plans.rows.size(), 2u);
  CHECK(!h.plans.warn);
  int in_book = 0;
  for(const auto &r : h.plans.rows) {
    in_book += r[8] == "in book";
    CHECK_EQ(r[9], std::string("9.70 9.60"));
  }
  CHECK_EQ(in_book, 1);
  // no plan book: a warning note, the book still shown
  fs::remove(osa + "/screeners/tam/reports/tam_plans.json");
  HoldView h2 = read_hold(d, osa, "tamx");
  CHECK(h2.plans.warn && h2.plans.note.find("no plan book") == 0);
  CHECK_EQ(h2.positions.rows.size(), 1u);
}

TEST(picks_page_writes_what_the_picks_command_writes) {
  std::string d = osa_test::scratch("pages_picks");
  Ts now = at(600);
  PickAsk a;
  a.ticker = "abc";
  a.reason = "gui test";
  a.user = "tester";
  std::string msg;
  CHECK(picks_add(d, a, now, msg));
  CHECK(msg.find("added ABC (manual:tester") == 0);
  InfoTable t = read_picks(d, now);
  CHECK_EQ(t.rows.size(), 1u);
  CHECK_EQ(t.rows[0][0], std::string("ABC"));
  CHECK_EQ(t.rows[0][2], std::string("manual:tester"));
  // the same files the CLI's library reads: requests.jsonl and active.json under staging/osa_data/picks
  std::string folder = d + "/staging/osa_data/picks";
  CHECK(fs::exists(folder + "/requests.jsonl") && fs::exists(folder + "/active.json"));
  CHECK_EQ(lists::picks::read_requests(folder, nullptr).size(), 1u);
  // a bad ticker writes nothing
  PickAsk bad;
  bad.ticker = "not a ticker!";
  CHECK(!picks_add(d, bad, now, msg));
  CHECK(msg.find("not written") == 0);
  CHECK_EQ(lists::picks::read_requests(folder, nullptr).size(), 1u);
  CHECK(picks_remove(d, a, now + 60, msg));
  InfoTable t2 = read_picks(d, now + 60);
  CHECK(t2.rows.size() == 1u && t2.rows[0][2] == "no active picks");
  CHECK(t2.note.find("kept out of the feeds: ABC") != std::string::npos);
}

TEST(report_page_reads_the_daily_report) {
  std::string d = osa_test::scratch("pages_report");
  J rep{{"schema", "osa_report/1"},
        {"day", DAY},
        {"production", "alpha"},
        {"all", {{"line", "all cores: +$120.00 green"}}},
        {"regime", {{"current", "bull"}}},
        {"alerts", J::array()},
        {"cores",
         {{"alpha", {{"line", "alpha: +$100.00 green"}, {"gate", {{"status", "pass"}}}, {"regime", {{"declared", "bull"}, {"match", true}}}, {"alerts", J::array()}}},
          {"beta", {{"line", "beta: +$20.00 green"}, {"gate", {{"status", "fail"}}}, {"regime", {{"declared", "bear"}, {"current", "bull"}, {"match", false}}},
                    {"alerts", J::array({"x"})}}}}}};
  put(d + "/reports/report_" + std::string(DAY) + ".json", rep.dump(1));
  put(d + "/reports/report_" + std::string(DAY) + ".txt", "the report text\n");
  put(d + "/reports/report_2026-12-10.json", "{}");
  std::vector<std::string> days = report_days(d);
  CHECK(days.size() == 2 && days[0] == DAY);
  ReportView r = read_report(d, DAY);
  CHECK(r.have);
  CHECK(r.head.find("production alpha") != std::string::npos && r.head.find("regime bull") != std::string::npos);
  CHECK_EQ(r.cores.rows.size(), 3u);
  CHECK_EQ(r.cores.rows[0][0], std::string("(all cores)"));
  CHECK_EQ(r.cores.details[0], std::string("the report text\n"));
  CHECK_EQ(r.cores.rows[2][2], std::string("fail"));
  CHECK_EQ(r.cores.rows[2][3], std::string("bear (not bull)"));
  CHECK_EQ(r.cores.rows[2][4], std::string("1"));
}

TEST(system_page_readiness_alerts_and_audit_verify) {
  std::string d = osa_test::scratch("pages_system");
  Ts now = at(600);
  J run{{"schema", "ready/1"}, {"day", DAY}, {"run", "0900"}, {"verdict", "FAIL"}, {"blocks_prod", true},
        {"checks", J::array({J{{"check", 1}, {"id", "manager"}, {"name", "manager"}, {"status", "PASS"}, {"reason", "running"}, {"scope", "system"}, {"blocks", false}},
                             J{{"check", 11}, {"id", "keys"}, {"name", "keys"}, {"status", "FAIL"}, {"reason", "missing x"}, {"scope", "system"}, {"blocks", true}}})}};
  put(d + "/var/ready/latest.json", run.dump(1));
  InfoTable rd = read_readiness(d, now);
  CHECK_EQ(rd.rows.size(), 2u);
  CHECK_EQ(rd.rows[1][1], std::string("FAIL"));
  CHECK_EQ(rd.rows[1][4], std::string("yes"));
  CHECK(rd.warn);
  append(d + "/var/alerts.jsonl", "{\"time\":\"2026-12-11T09:00:00\",\"level\":\"warn\",\"key\":\"a\",\"text\":\"first\"}\n");
  append(d + "/var/alerts.jsonl", "{\"time\":\"2026-12-11T09:05:00\",\"level\":\"error\",\"key\":\"b\",\"text\":\"second\"}\n{\"time\":");
  InfoTable al = read_alert_table(d);
  CHECK_EQ(al.rows.size(), 2u);   // the torn last line is skipped
  CHECK_EQ(al.rows[0][3], std::string("second"));
  // the audit trail, written by the audit module's own sink, then verified and broken
  {
    audit::ChainOptions o;
    o.dir = d + "/audit";
    o.clock = [now] { return now; };
    audit::JsonlChainSink sink(o);
    for(int i = 0; i < 3; i++) {
      audit::AuditEvent e;
      e.type = "halt";
      e.epoch = now + i;
      e.actor = audit::kOwnerManual;
      e.payload = J{{"reason", "test " + std::to_string(i)}};
      sink.emit(e);
    }
  }
  std::vector<std::string> ad = audit_day_list(d);
  CHECK(ad.size() == 1 && ad[0] == DAY);
  InfoTable au = read_audit(d, DAY);
  CHECK_EQ(au.rows.size(), 3u);
  CHECK_EQ(au.rows[0][0], std::string("3"));   // newest first
  CHECK(audit_verify(d).rfind("OK", 0) == 0);
  std::string p = d + "/audit/" + std::string(DAY) + ".jsonl", text;
  read_text(p, text);
  size_t at_reason = text.find("test 1");
  CHECK(at_reason != std::string::npos);
  text[at_reason + 5] = '9';
  put(p, text);
  CHECK(audit_verify(d).rfind("BROKEN", 0) == 0);
}

TEST(memory_page_lists_versions_read_only) {
  std::string d = osa_test::scratch("pages_memory");
  core_from(d, "ai_trader", "aix");
  std::string folder = ai_memory_folder(d, "aix");
  {
    FilesAiMemory m(folder, "aix", MemoryCaps{});
    std::string id;
    CHECK(m.write_notes_version(DAY, "first lesson\n", "", "review", at(1000), id));
    CHECK(m.write_notes_version(DAY, "second lesson\n", "", "review", at(1010), id));
  }
  std::vector<std::string> mc = memory_cores(d);
  CHECK(mc.size() == 1 && mc[0] == "aix");
  auto list = [&] {
    std::string all;
    for(auto it = fs::recursive_directory_iterator(folder); it != fs::recursive_directory_iterator(); ++it)
      if(it->is_regular_file()) all += it->path().string() + ":" + std::to_string(fs::file_size(it->path())) + "\n";
    return all;
  };
  std::string before = list();
  InfoTable t = read_memory_versions(d, "aix");
  CHECK_EQ(t.rows.size(), 2u);
  CHECK_EQ(t.rows[0][1], std::string("*"));   // newest first, the current one marked
  CHECK_EQ(t.details[0], std::string("second lesson\n"));
  CHECK_EQ(t.details[1], std::string("first lesson\n"));
  CHECK(t.note.find("osa ai memory rollback aix VERSION") != std::string::npos);
  CHECK_EQ(list(), before);   // read only
}

static std::string item_line(const std::string &title, Ts t, const std::string &sym, const std::string &api) {
  auto it = news::make_item(api, title, news::When::at(t), {sym}, "https://news.example.invalid/" + sym, "a summary", "Wire", "news", nullptr, t);
  return it ? news::to_line(*it) + "\n" : "";
}

TEST(news_window_tail_filters_and_hot_list) {
  std::string d = osa_test::scratch("pages_news"), osa = d + "/osa";
  std::string osa_store = osa + "/db/news/store/" + std::string(DAY) + "/news.jsonl";
  // the old OSA's store is read until osa_prod has its own day file
  put(osa_store, item_line("ABC wins a large contract", at(8 * 60), "ABC", "finviz") +
                     item_line("DEF prices an offering", at(11 * 60), "DEF", "alpaca"));
  NewsTail t;
  t.open(d, osa, DAY);
  CHECK(t.source().find("old_osa") == 0);
  CHECK(t.refresh());
  CHECK_EQ(t.items().size(), 2u);
  CHECK(!t.refresh());   // nothing new: nothing read
  // a torn last line waits for its end; then it is read once
  std::string third = item_line("GHI halted", at(17 * 60), "GHI", "nasdaq_halts");
  append(osa_store, third.substr(0, 20));
  CHECK(!t.refresh());
  append(osa_store, third.substr(20));
  CHECK(t.refresh());
  CHECK_EQ(t.items().size(), 3u);
  CHECK_EQ(t.bad_lines(), 0);
  // the hot list marks its items
  J hot{{"items", J::array({J{{"id", t.items()[0].id}, {"symbol", "ABC"}, {"rating", "up_lot"}, {"check", {{"verdict", "pass"}, {"rating_after", "up_lot"}}}}})}};
  put(osa + "/news/hot/hot_list.json", hot.dump());
  CHECK(t.refresh_hot(osa));
  CHECK(!t.refresh_hot(osa));
  CHECK(t.items()[0].hot && t.items()[0].hot_verdict == "pass");
  CHECK(news_detail(t.items()[0]).find("HOT: check pass") != std::string::npos);
  NewsFilter f;
  std::vector<const NewsRow *> all = filter_news(t.items(), f);
  CHECK(all.size() == 3 && all[0]->symbols[0] == "GHI");   // newest first
  f.hot_only = true;
  CHECK_EQ(filter_news(t.items(), f).size(), 1u);
  f = NewsFilter();
  f.ticker = "DEF";
  CHECK_EQ(filter_news(t.items(), f).size(), 1u);
  f = NewsFilter();
  f.session = "pre";
  CHECK(filter_news(t.items(), f).size() == 1 && filter_news(t.items(), f)[0]->symbols[0] == "ABC");
  f.session = "after";
  CHECK_EQ(filter_news(t.items(), f).size(), 1u);
  f = NewsFilter();
  f.api = "alpaca";
  CHECK_EQ(filter_news(t.items(), f).size(), 1u);
  CHECK_EQ(news_session(at(3 * 60)), std::string("overnight"));
  // osa_prod's own store wins once it has the day
  put(d + "/news/items/" + std::string(DAY) + ".jsonl", item_line("JKL news", at(12 * 60), "JKL", "finviz"));
  t.open(d, osa, DAY);
  CHECK_EQ(t.source(), std::string("osa_prod news store"));
  CHECK(t.refresh());
  CHECK_EQ(t.items().size(), 1u);
  std::vector<std::string> nd = news_days(d, osa);
  CHECK(nd.size() == 1 && nd[0] == DAY);
  // the sources' status
  put(d + "/news/status/finviz.json", "{\"source\":\"finviz\",\"last_success\":" + std::to_string(at(600)) + ",\"failures_in_row\":0,"
                                      "\"items_today\":5,\"new_today\":2,\"last_error\":\"\"}");
  put(d + "/news/status.json", "{\"time\":" + std::to_string(at(600)) + ",\"time_et\":\"2026-12-11T10:00:00\",\"stale\":false,"
                               "\"sources\":{\"finviz\":{\"stale\":false,\"failing\":false}}}");
  InfoTable s = read_news_sources(d, at(602));
  CHECK_EQ(s.rows.size(), 1u);
  CHECK_EQ(s.rows[0][1], std::string("ok"));
  CHECK_EQ(s.rows[0][6], std::string("5 / 2"));
  CHECK(!s.warn);
  CHECK(read_news_sources(d, at(640)).warn);   // checked 40 minutes ago
}

// A481: a short ticket: its stop over the price and its target under it, on a core that may sell short
TEST(a481_manual_short_ticket) {
  std::string d = osa_test::scratch("pages_short_ticket");
  core_from(d, "short_bias", "shorts");
  core_from(d, "public", "longs");
  core_from(d, "tam_public", "holds");
  CHECK(read_core_card(d, "shorts", "", ManagerView()).allow_short);
  CHECK(!read_core_card(d, "longs", "", ManagerView()).allow_short);
  ManualOrder o;
  o.core = "shorts";
  o.action = "short";
  o.symbol = "ABC";
  o.shares = 100;
  o.limit = 10;
  o.stop = 10.5;
  o.target = 9;
  J j;
  std::vector<std::string> errs;
  CHECK(build_manual_request(d, o, at(600), 1, j, errs));
  CHECK_EQ(j["action"], J("short"));
  CHECK_EQ(j["stop"], J(10.5));
  CHECK_EQ(j["target"], J(9.0));
  o.stop = 9.5;
  o.target = 11;
  CHECK(!build_manual_request(d, o, at(600), 1, j, errs));
  CHECK_EQ(errs.size(), 2u);
  if(errs.size() == 2) {
    CHECK_EQ(errs[0], std::string("the stop must be over the limit"));
    CHECK_EQ(errs[1], std::string("the target must be under the limit"));
  }
  o.stop = 10.5;
  o.target = 0;
  for(const char *core : {"longs", "holds"}) {
    o.core = core;
    errs.clear();
    CHECK(!build_manual_request(d, o, at(600), 1, j, errs));
    CHECK(errs.size() == 1 && errs[0].find("nothing short") != std::string::npos);
  }
}

TEST(manual_ticket_of_a_hold_core) {
  std::string d = osa_test::scratch("pages_hold_manual");
  core_from(d, "tam_public", "tamx");
  ManualOrder o;
  o.core = "tamx";
  o.action = "buy";
  o.symbol = "ABC";
  o.shares = 10;
  o.limit = 10;
  o.stop = 9;
  J j;
  std::vector<std::string> errs;
  CHECK(!build_manual_request(d, o, at(600), 1, j, errs));   // hold.manual_buys is false (the default)
  CHECK(errs.size() == 1 && errs[0].find("this core takes no manual buys") == 0);
  CHECK(!read_core_card(d, "tamx", "", ManagerView()).manual_buys);
  o.action = "sell";
  o.stop = o.limit = 0;
  errs.clear();
  CHECK(!build_manual_request(d, o, at(600), 1, j, errs));
  CHECK(errs.size() == 1 && errs[0].find("whole position") != std::string::npos);
  o.shares = 0;
  errs.clear();
  CHECK(build_manual_request(d, o, at(600), 1, j, errs));
  CHECK_EQ(j["action"], J("sell"));
  o.action = "cancel";
  CHECK(build_manual_request(d, o, at(600), 1, j, errs));
  o.action = "flatten";
  o.symbol = "";
  CHECK(build_manual_request(d, o, at(600), 1, j, errs));
}

// Hold cores take the owner's manual buy tickets again (HoldCore::manual_buy):
// a tam_rules / fam_rules core in virtual with hold.manual_buys true; whole shares at a limit, an optional stop under
// it, targets over it, days 1-60 (default 5). The request schema of that branch: shares, limit, stop (null = none),
// targets, days
TEST(manual_buy_ticket_of_a_hold_core) {
  std::string d = osa_test::scratch("pages_hold_buy");
  core_from(d, "tam_public", "tamd");
  J cj;
  read_json(d + "/cores/tamd/core.json", cj);
  cj["hold"]["manual_buys"] = true;
  put(d + "/cores/tamd/core.json", cj.dump(2) + "\n");
  CHECK(hold_buy_refusal(d, "tamd").empty());
  CHECK(core_manual_buys(d, "tamd"));
  ManualOrder o;
  o.core = "tamd";
  o.action = "buy";
  o.symbol = "ABC";
  o.shares = 20;
  o.limit = 10;
  o.targets = {13, 12};
  o.days = 3;
  J j;
  std::vector<std::string> errs;
  CHECK(build_manual_request(d, o, at(600), 7, j, errs));   // no stop: allowed
  CHECK_EQ(j["schema"], J("manual_order/1"));
  CHECK_EQ(j["shares"], J(20));
  CHECK_EQ(j["limit"], J(10.0));
  CHECK(j["stop"].is_null());
  CHECK_EQ(j["targets"], J::array({12.0, 13.0}));
  CHECK_EQ(j["days"], J(3));
  CHECK(!j.contains("target"));
  o.targets.clear();
  o.target = 11;   // a single target still works
  o.days = 0;
  o.stop = 9;
  CHECK(build_manual_request(d, o, at(600), 7, j, errs));
  CHECK_EQ(j["targets"], J::array({11.0}));
  CHECK_EQ(j["days"], J(5));
  CHECK_EQ(j["stop"], J(9.0));
  // refusals: dollars, no limit, stop over the limit, a target under it, days out of range
  o.stop = 10.5;
  o.target = 9.5;
  o.days = 61;
  CHECK(!build_manual_request(d, o, at(600), 7, j, errs));
  CHECK_EQ(errs.size(), 3u);
  CHECK_EQ(errs[0], std::string("the stop must be under the limit"));
  CHECK_EQ(errs[1], std::string("targets must be over the limit"));
  CHECK_EQ(errs[2], std::string("days: must be a whole number from 1 to 60"));
  errs.clear();
  ManualOrder m;
  m.core = "tamd";
  m.action = "buy";
  m.symbol = "ABC";
  m.dollars = 500;
  CHECK(!build_manual_request(d, m, at(600), 7, j, errs));
  CHECK(std::find(errs.begin(), errs.end(), "a hold core's manual buy is sized in shares") != errs.end());
  CHECK(std::find(errs.begin(), errs.end(), "a hold core's manual buy needs a limit (a DAY limit order each day)") != errs.end());
  errs.clear();
  // a partial hold sale stays refused; a full one is written
  ManualOrder s;
  s.core = "tamd";
  s.action = "sell";
  s.symbol = "ABC";
  s.shares = 5;
  CHECK(!build_manual_request(d, s, at(600), 7, j, errs));
  errs.clear();
  s.shares = 0;
  CHECK(build_manual_request(d, s, at(600), 7, j, errs));
  // not virtual, or not a tam / fam rules core: no buy ticket
  cj["run_mode"] = "paper";
  put(d + "/cores/tamd/core.json", cj.dump(2) + "\n");
  CHECK(!hold_buy_refusal(d, "tamd").empty());
  std::vector<double> px;
  CHECK(parse_prices(" 12.5 14,16 ", px) && px == std::vector<double>({12.5, 14, 16}));
  CHECK(!parse_prices("12 x", px));
  // the card: a waiting ticket from hold/book.json "tickets" and a manual position
  cj["run_mode"] = "virtual";
  put(d + "/cores/tamd/core.json", cj.dump(2) + "\n");
  J book{{"positions", {{"manual-tam-XYZ-20261214100000",
                         {{"open", true}, {"shares", 10}, {"cost", 100000}, {"plan", {{"product", "XYZ"}, {"manual", true}}}}}}},
         {"orders", J::array()},
         {"closed", J::array()},
         {"tickets", {{"manual-tam-ABC-20261215100000",
                       {{"id", "manual-tam-ABC-20261215100000"}, {"product", "ABC"}, {"manual", true}, {"shares", 20},
                        {"entry_high", 10.0}, {"entry_low", 10.0}, {"stop", 0.0},
                        {"targets", J::array({J{{"price", 12.0}, {"part", 0.5}}, J{{"price", 13.0}, {"part", 1.0}}})},
                        {"entry_by", "2026-12-18T16:00:00-05:00"}}}}}};
  put(d + "/cores/tamd/hold/book.json", book.dump(1));
  CoreCard c = read_core_card(d, "tamd", "", ManagerView());
  CHECK(c.manual_buys);
  CHECK_EQ(c.positions.size(), 1u);
  CHECK(c.positions[0].manual);
  CHECK_EQ(c.tickets.size(), 1u);
  CHECK_EQ(c.tickets[0].symbol, std::string("ABC"));
  CHECK_EQ(c.tickets[0].shares, 20LL);
  CHECK_EQ(c.tickets[0].limit, 10.0);
  CHECK(c.tickets[0].targets == std::vector<double>({12.0, 13.0}));
  // the manager's answer (manual/done) shows its refusal reason
  put(d + "/cores/tamd/manual/done/20261215T100000-0007.json",
      J{{"id", "20261215T100000-0007"}, {"action", "buy"}, {"symbol", "ABC"}, {"shares", 20}, {"limit", 10.0}, {"targets", {12.0}},
        {"days", 5}, {"result", {{"status", "refused"}, {"reason", "ABC already has an open manual ticket (cancel it first)"}}}}
          .dump());
  std::vector<ManualRow> rows = read_manual(d, "tamd");
  CHECK_EQ(rows.size(), 1u);
  CHECK_EQ(rows[0].status, std::string("refused"));
  CHECK(rows[0].reason.find("already has an open manual ticket") != std::string::npos);
  CHECK_EQ(rows[0].target, std::string("12.0, 5 days"));
}

// The owner: a manual trade can sell a position a core opened. The ticket for a SIP core: every share (no size) or a
// part; for a hold core: the whole position. The manager works them (test_manual_orders manual_sell_all_no_rebuy_no_orphan_stop,
// manual_partial_sell_keeps_exits_for_the_rest, manual_cover_short; test_hold manual_sell_of_a_hold_position)
TEST(manual_ticket_sells_a_core_position) {
  std::string d = osa_test::scratch("pages_manual_sell");
  core_from(d, "public", "alpha");
  core_from(d, "tam_public", "tamx");
  std::vector<std::string> errs;
  J j;
  ManualOrder o;
  o.core = "alpha";
  o.action = "sell";
  o.symbol = "ABC";
  CHECK(build_manual_request(d, o, at(600), 1, j, errs));   // all
  CHECK(!j.contains("shares"));
  std::string path;
  CHECK(write_manual_request(d, j, path));
  CHECK(fs::exists(d + "/cores/alpha/manual/requests/" + j["id"].get<std::string>() + ".json"));
  o.shares = 40;                                            // a part
  CHECK(build_manual_request(d, o, at(601), 2, j, errs));
  CHECK_EQ(j["shares"], J(40));
  o.limit = 10.25;                                          // at a limit
  CHECK(build_manual_request(d, o, at(602), 3, j, errs));
  CHECK_EQ(j["limit"], J(10.25));
  o.core = "tamx";                                          // a hold core: the whole position
  o.shares = 0;
  o.limit = 0;
  CHECK(build_manual_request(d, o, at(603), 4, j, errs));
  CHECK(write_manual_request(d, j, path));
  CHECK_EQ(read_manual(d, "tamx").size(), 1u);
  CHECK(errs.empty());
}

TEST(sip_window_hides_scale_in_columns_and_text) {
  // owner 12/15: no scaling in; the files still carry the columns until the takeover, the window never shows them
  for(const char *c : {"Entry_Style", "Add_Price", "add_zone_low", "Scale_Plan"}) CHECK(hidden_plan_column(c));
  for(const char *c : {"Buy_Start", "Stop_Exit", "Sell_Target_1", "Entry_State", "Ticker"}) CHECK(!hidden_plan_column(c));
  CHECK_EQ(shown_plan_value("Add_Price", "9.80"), std::string(""));
  CHECK_EQ(shown_plan_value("Entry_State", "In add zone"), std::string(""));
  CHECK_EQ(shown_plan_value("Entry_State", "Scale in on dip"), std::string(""));
  CHECK_EQ(shown_plan_value("Entry_State", "Entry still ok"), std::string("Entry still ok"));
  CHECK_EQ(shown_plan_value("Buy_Start", "10.00"), std::string("10.00"));
}

TEST(sip_confidence_page) {
  std::string d = osa_test::scratch("pages_confidence");
  ConfidenceView none = read_confidence(d);
  CHECK(!none.have && none.head.find("no confidence file yet") == 0);
  CHECK_EQ(confidence_path(d), d + "/staging/osa_data/screeners/sip/validation/sip_confidence.json");
  CHECK(read_confidence(d).sessions.note.find("no session scores file yet") == 0);
  // the sip_confidence/2 schema of `osa_services sip confidence` (confidence branch a6776ba): a fixture of its keys
  J m{{"schema", "sip_confidence/2"},
      {"overall", {{"taken", 120}, {"win_rate", 0.55}, {"avg_r", 0.31}}},
      {"confidence", {{"score", 62.5}, {"label", "Moderate"}, {"sample", 120}, {"provisional", false}, {"basis", "120 validated trades"}}},
      {"calibration", J::array({J{{"band", "55-70"}, {"taken", 40}, {"win_rate", 0.6}, {"avg_r", 0.4}, {"min_sample", false}}})},
      {"buckets", J::array({J{{"bucket", "Breakout|55-70"}, {"kind", "setup_band"}, {"confidence", 70.0}, {"taken", 25}, {"win_rate", 0.64},
                              {"avg_r", 0.5}, {"min_sample", false}}})},
      {"picks", J::array({J{{"session", "regular"}, {"rank", 1}, {"symbol", "ABC"}, {"setup", "Breakout"}, {"score", 66.0}, {"band", "55-70"},
                            {"confidence", 70.0}, {"label", "Strong"}, {"bucket", "Breakout|55-70"}, {"sample", 25}, {"win_rate", 0.64},
                            {"min_sample", false}, {"avg_r", 0.5}, {"target_rate", 0.4}, {"stop_rate", 0.2}},
                          J{{"session", "regular"}, {"rank", 2}, {"symbol", "DEF"}, {"setup", "Scale-in"}, {"score", 50.0}, {"confidence", 12.0},
                            {"label", "Low (provisional)"}, {"bucket", "Scale-in"}, {"sample", 4}, {"min_sample", true}}})},
      {"patterns", {{"collapse_risk", J::array({J{{"group", "High"}, {"taken", 12}, {"win_rate", 0.33}, {"avg_r", -0.2}, {"min_sample", true}}})},
                    {"setup", J::array({J{{"group", "Breakout"}, {"taken", 30}, {"win_rate", 0.6}, {"avg_r", 0.45}, {"min_sample", false}}})}}},
      {"trader_check", J::array({J{{"setup", "Breakout"}, {"trades", 8}, {"wins", 5}, {"win_rate", 0.625}, {"avg_r", 0.3}, {"min_sample", true}}})},
      {"plans", J::array({"Keep collecting results.", "The average loss is -3.0%: lean more on Scale-in entries."})},
      {"days", 10}, {"first_day", "2026-12-01"}, {"last_day", "2026-12-11"}, {"records", 120}, {"source", "own"}, {"min_samples", 20},
      {"generated", "2026-12-11T16:40:00"}};
  put(d + "/staging/osa_data/screeners/sip/validation/sip_confidence.json", m.dump(1));
  ConfidenceView c = read_confidence(d);
  CHECK(c.have);
  CHECK(c.head.find("Confidence 62.5 / 100: Moderate") == 0);
  CHECK_EQ(c.picks.rows.size(), 2u);
  CHECK_EQ(c.picks.rows[0][5], std::string("70.0"));
  CHECK_EQ(c.picks.rows[0][9], std::string("met"));
  CHECK_EQ(c.picks.rows[1][9], std::string("under (provisional)"));   // the min-sample flag
  CHECK_EQ(c.picks.rows[0][10], std::string("64.0%"));
  CHECK_EQ(c.picks.rows[1][3], std::string(""));   // no scale-in text (owner 12/15)
  CHECK_EQ(c.calibration.rows[0][8], std::string("yes"));
  CHECK_EQ(c.buckets.rows.size(), 1u);
  CHECK_EQ(c.plans, std::string("- Keep collecting results.\n"));
  // results by group: the patterns in a fixed order, then the trader check
  CHECK_EQ(c.groups.rows.size(), 3u);
  CHECK_EQ(c.groups.rows[0][0], std::string("collapse risk"));
  CHECK_EQ(c.groups.rows[0][3], std::string("33.0%"));
  CHECK_EQ(c.groups.rows[0][7], std::string("no"));
  CHECK_EQ(c.groups.rows[1][1], std::string("Breakout"));
  CHECK_EQ(c.groups.rows[2][0], std::string("trader check"));
  CHECK_EQ(c.groups.rows[2][2], std::string("8"));
  // today's picks list: a Confidence column after Day_Trade_Score, by ticker, with the min-sample flag
  CsvTable t;
  t.header = {"DT_Rank", "Ticker", "Day_Trade_Score", "Buy_Start"};
  t.rows = {{"1", "ABC", "66", "10"}, {"2", "DEF", "50", "5"}, {"3", "XYZ", "40", "2"}};
  add_confidence_column(t, d);
  CHECK_EQ(t.col("Confidence"), 3);
  CHECK_EQ(t.get(0, "Confidence"), std::string("70.0"));
  CHECK_EQ(t.get(1, "Confidence"), std::string("12.0 (min sample)"));
  CHECK_EQ(t.get(2, "Confidence"), std::string(""));
  CHECK_EQ(t.get(0, "Buy_Start"), std::string("10"));
  // the session scores (build_session_scores' keys): sessions in phase order then the day, newest day first
  J sessions{{"days",
              {{"2026-12-10", {{"day", "2026-12-10"}, {"sessions", {{"regular", {{"phase", "regular"}, {"label", "Regular"}, {"status", "final"},
                                                                                {"score", 55.0}, {"taken", 3}, {"win_rate", 0.6667}}}}},
                               {"combined", {{"phase", "day"}, {"label", "Combined"}, {"status", "final"}, {"score", 55.0}}}}},
               {"2026-12-11", {{"day", "2026-12-11"},
                               {"sessions", {{"pre", {{"phase", "pre"}, {"label", "Premarket"}, {"status", "final"}, {"score", 48.5},
                                                      {"picks", 5}, {"taken", 2}, {"wins", 1}, {"win_rate", 0.5}, {"avg_result", 0.0123},
                                                      {"net_dollars", 41.5}}},
                                             {"regular", {{"phase", "regular"}, {"label", "Regular"}, {"status", "live"}}}}},
                               {"combined", {{"phase", "day"}, {"label", "Combined"}, {"status", "live"}, {"score", 48.5}}}}}}},
             {"updated", "2026-12-11 16:40"},
             {"shares", 100},
             {"averages", {{"pre", {{"avg_score", 48.5}, {"days", 1}, {"taken", 2}}}, {"day", {{"avg_score", 55.0}, {"days", 1}, {"taken", 3}}}}}};
  put(d + "/staging/osa_data/screeners/sip/validation/sip_session_scores.json", sessions.dump(1));
  ConfidenceView s = read_confidence(d);
  CHECK_EQ(session_scores_path(d), d + "/staging/osa_data/screeners/sip/validation/sip_session_scores.json");
  CHECK_EQ(s.sessions.rows.size(), 5u);
  CHECK_EQ(s.sessions.rows[0][0], std::string("2026-12-11"));
  CHECK_EQ(s.sessions.rows[0][1], std::string("Premarket"));
  CHECK_EQ(s.sessions.rows[0][3], std::string("48.5"));
  CHECK_EQ(s.sessions.rows[0][7], std::string("50.0%"));
  CHECK_EQ(s.sessions.rows[0][8], std::string("1.2%"));
  CHECK_EQ(s.sessions.rows[1][2], std::string("live"));
  CHECK_EQ(s.sessions.rows[2][1], std::string("Combined"));
  CHECK_EQ(s.sessions.rows[4][0], std::string("2026-12-10"));
  CHECK(s.sessions.note.find("pre 48.5 over 1d") != std::string::npos);
  put(d + "/staging/osa_data/screeners/sip/validation/sip_confidence.json", "{\"schema\":\"sip_confidence/1\"}");
  CHECK(read_confidence(d).head.find("not a sip_confidence/2 file") == 0);
}

TEST_MAIN()
