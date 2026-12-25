// SPDX-License-Identifier: GPL-3.0-or-later
// The news files OOA and OTT read from the old OSA, written by osa_prod byte for byte. The fixtures are real lines copied
// read-only from the old OSA's data on 12/14 (cpp/tests/fixtures/news/contract): the store day file of 2026-12-11
// (db/news/store/<day>/news.jsonl), the bus (news/bus/events.jsonl, wake), the halts alert file and watch.json.
#include <chrono>
#include <filesystem>
#include <fstream>
#include <set>
#include <sstream>

#include "calendar.h"
#include "json_io.h"
#include "news_contract.h"
#include "news_events.h"
#include "news_rating.h"
#include "news_source.h"
#include "news_store.h"
#include "test_main.h"

using namespace osa;
using namespace osa::news;

static std::string fx(const std::string &f) { return std::string(OSA_BUILD_REPO) + "/tests/fixtures/news/contract/" + f; }

static std::vector<std::string> lines_of(const std::string &path) {
  std::string t;
  read_text(path, t);
  std::vector<std::string> out;
  std::stringstream ss(t);
  std::string l;
  while(std::getline(ss, l))
    if(!l.empty()) out.push_back(l);
  return out;
}

TEST(store_lines_round_trip_byte_for_byte) {
  auto lines = lines_of(fx("store_lines.jsonl"));
  CHECK(lines.size() >= 30);
  for(const auto &l : lines) {
    Item i;
    CHECK(from_line(l, i));
    std::string back = to_line(i);
    if(back != l) std::cout << "old_osa: " << l << "\nv2:       " << back << "\n";
    CHECK(back == l);
  }
}

TEST(item_id_is_old_osas_id) {
  // the id is SHA-1 of the normalized title and the US Eastern day: osa_prod computes the same one, so OOA's feed reader
  // (which keeps the last line of each id) and the old OSA's store agree on what one item is
  for(const auto &l : lines_of(fx("store_lines.jsonl"))) {
    Item i;
    CHECK(from_line(l, i));
    if(item_id(i.title, i.time) != i.id) std::cout << "id " << i.id << " != " << item_id(i.title, i.time) << " for " << i.title << "\n";
    CHECK_EQ(item_id(i.title, i.time), i.id);
  }
}

TEST(rating_is_old_osas_rating) {
  int same = 0, n = 0;
  for(const auto &l : lines_of(fx("store_lines.jsonl"))) {
    Item i;
    CHECK(from_line(l, i));
    Item r = i;
    rate(r);
    n++;
    if(r.rating == i.rating && r.rating_rule == i.rating_rule && r.rating_conf == i.rating_conf) same++;
    else std::cout << "rating " << i.rating << "/" << i.rating_rule << " osa_prod " << r.rating << "/" << r.rating_rule << ": " << i.title << "\n";
  }
  CHECK_EQ(same, n);
}

TEST(tags_are_old_osas_tags_for_news_items) {
  for(const auto &l : lines_of(fx("store_lines.jsonl"))) {
    Item i;
    CHECK(from_line(l, i));
    if(i.kind != "news" || i.apis.size() > 1) continue;   // filings / halts carry their own tags; merges join tags
    auto t = tag_text(i.title + " " + i.summary);
    if(t != i.tags) std::cout << "tags differ: " << i.title << "\n";
    CHECK(t == i.tags);
  }
}

TEST(bus_lines_are_old_osas_bytes) {
  // news/bus/events.jsonl: OTT's runners scan and `ott watch halts` read kind, symbols, ts, rating, title
  auto lines = lines_of(fx("bus_lines.jsonl"));
  CHECK(lines.size() >= 7);
  for(const auto &l : lines) {
    OJ j = OJ::parse(l);
    std::vector<std::string> syms;
    for(auto &s : j["symbols"]) syms.push_back(s.get<std::string>());
    std::string prod_root = bus_line(j["id"], j["time"], j["ts"].get<double>(), j["kind"], syms, j["rating"], j["title"], j["source"], j["by"]);
    if(prod_root != l) std::cout << "old_osa: " << l << "\nv2:       " << prod_root << "\n";
    CHECK(prod_root == l);
  }
  std::string w;
  CHECK(read_text(fx("wake.json"), w));
  OJ j = OJ::parse(w);
  std::vector<std::string> syms;
  for(auto &s : j["symbols"]) syms.push_back(s.get<std::string>());
  CHECK(wake_text(j["time"].get<double>(), j["id"], j["kind"], syms) == w);
}

TEST(halts_alert_file_is_old_osas_bytes) {
  // var/osa_news_manager/cpp_alert_feed_nasdaq_halts.json: OTT's osa_halts_failing reads "at"
  std::string t;
  CHECK(read_text(fx("halts_alert.json"), t));
  OJ j = OJ::parse(t);
  CHECK(halts_alert_text(j["at"].get<double>(), j["local"], j["reason"]) == t);
}

TEST(watch_json_format_is_old_osas) {
  // news/watch.json: compact JSON, keys updated, host, symbols {SYM: {tier, sources, polled}} (OTT osa_news_watch)
  std::string t;
  CHECK(read_text(fx("watch.json"), t));
  OJ j = OJ::parse(t);
  CHECK(j.dump(-1, ' ', true) == t);
  std::string prod_root = osa_test::scratch("nc_watch"), st = prod_root + "/staging";
  CHECK(atomic_write(prod_root + "/watch_in.json", t));
  ExportReport r = export_contract(prod_root, st, prod_root + "/watch_in.json", 1797295904, "test-host");
  CHECK(r.watch);
  OJ out;
  std::string ot;
  CHECK(read_text(st + "/news/watch.json", ot));
  out = OJ::parse(ot);
  CHECK(out.dump(-1, ' ', true) == ot);   // the same writer
  std::vector<std::string> keys;
  for(auto it = out.begin(); it != out.end(); ++it) keys.push_back(it.key());
  CHECK((keys == std::vector<std::string>{"updated", "host", "symbols"}));
  CHECK(out["updated"].is_number_float());
  CHECK_EQ(out["symbols"].size(), j["symbols"].size());
  for(auto it = j["symbols"].begin(); it != j["symbols"].end(); ++it) {
    CHECK(out["symbols"].contains(it.key()));
    CHECK(out["symbols"][it.key()]["sources"] == it.value()["sources"]);
    std::vector<std::string> sk;
    for(auto s = out["symbols"][it.key()].begin(); s != out["symbols"][it.key()].end(); ++s) sk.push_back(s.key());
    CHECK((sk == std::vector<std::string>{"tier", "sources", "polled"}));
  }
}

TEST(staging_store_is_the_osa_day_file_and_ooa_reads_it) {
  // OOA's reader (osa_news.sh feed: the store's day files, the last line of an id is the item; OOA ai_trader uses
  // time, title, rating, symbols) on the staging copy written by export_contract
  std::string prod_root = osa_test::scratch("nc_store"), st = prod_root + "/staging";
  Store store(prod_root);
  std::vector<Item> items;
  for(const auto &l : lines_of(fx("store_lines.jsonl"))) {
    Item i;
    from_line(l, i);
    if(et_day(i.time) == "2026-12-11") items.push_back(i);
  }
  Ts now = cal::from_et(cal::Date{2026, 12, 11}, 16 * 60);
  AddStats a = store.add(items, now);
  CHECK(a.ok);
  CHECK(a.new_items > 20);
  ExportReport r = export_contract(prod_root, st, "", now);
  CHECK(r.lines > 20);
  std::string mine, staged;
  CHECK(read_text(store.day_path("2026-12-11"), mine));
  CHECK(read_text(st + "/db/news/store/2026-12-11/news.jsonl", staged));
  CHECK(mine == staged);
  // a second export copies only what is new
  ExportReport r2 = export_contract(prod_root, st, "", now + 60);
  CHECK_EQ(r2.lines, 0);
  CHECK(read_text(st + "/db/news/store/2026-12-11/news.jsonl", staged));
  CHECK(mine == staged);
  std::map<std::string, OJ> last;
  for(const auto &l : lines_of(st + "/db/news/store/2026-12-11/news.jsonl")) {
    OJ j = OJ::parse(l);
    CHECK(j["time"].is_string() && j["title"].is_string() && j["rating"].is_string() && j["symbols"].is_array());
    last[j["id"].get<std::string>()] = j;
  }
  CHECK_EQ(last.size(), static_cast<size_t>(a.new_items));
}

TEST(bus_events_from_strong_items_read_as_otts_halts) {
  // OTT `watch halts`: lines with kind "halt", the ts in today's US Eastern day, the code in the title's (...)
  std::string prod_root = osa_test::scratch("nc_bus"), st = prod_root + "/staging";
  Store store(prod_root);
  Ts now = cal::from_et(cal::Date{2026, 12, 11}, 10 * 60);
  auto h = make_item("nasdaq_halts", "ABCD trading halted (H11 regulatory concern)", When::at(now - 120), {"ABCD"},
                     "https://example.invalid/halts", "Abcd Inc (NASDAQ)", "Nasdaq Trader", "halt", nullptr, now, OJ{{"reason", "H11"}, {"resumed", ""}});
  auto n = make_item("sec", "424B5 Abcd Inc.", When::at(now - 60), {"ABCD"}, "https://example.invalid/f", "", "SEC EDGAR", "filing", nullptr, now,
                     OJ{{"form", "424B5"}, {"role", "Filer"}});
  auto weak = make_item("finnhub", "Abcd shares edge higher", When::at(now - 30), {"ABCD"}, "https://example.invalid/w", "", "X", "news", nullptr, now);
  CHECK(h && n && weak);
  CHECK_EQ(h->rating, std::string("down_lot"));
  CHECK_EQ(n->rating, std::string("down_lot"));
  store.add({*h, *n, *weak}, now);
  ExportReport r = export_contract(prod_root, st, "", now);
  CHECK_EQ(r.bus_events, 2);
  auto lines = lines_of(st + "/news/bus/events.jsonl");
  CHECK_EQ(lines.size(), static_cast<size_t>(2));
  int halts = 0;
  for(const auto &l : lines) {
    OJ j = OJ::parse(l);
    if(j["kind"] == "halt") {
      halts++;
      std::string t = j["title"];
      CHECK(t.substr(t.find('(') + 1, 3) == "H11");
      CHECK(cal::et_iso(static_cast<Ts>(j["ts"].get<double>())).substr(0, 10) == "2026-12-11");
    }
    CHECK(j["source"].is_string() && j["source"].get<std::string>().front() == '[');
  }
  CHECK_EQ(halts, 1);
  // once per symbol, rule and rating a day: a second export of the same items adds nothing
  CHECK_EQ(export_contract(prod_root, st, "", now + 60).bus_events, 0);
  std::string wake;
  CHECK(read_text(st + "/news/bus/wake", wake));
  CHECK(wake.find("\"symbols\": [\"ABCD\"]") != std::string::npos);
}

// OTT's halts reader keeps only bus lines that contain the text "halt" and takes the halt code from the title's
// parentheses: the text after "(" up to the first space or ")" ("BURU trading halted (H11 regulatory concern)" gives
// H11). osa_prod's halt titles (the Nasdaq halts source, then the bus line) must keep that shape for every code: a known
// code with its reason, an unknown code alone, and a resumed halt (", resumed ... ET" after the parentheses).
static std::string code_in_parens(const std::string &title) {
  size_t a = title.find('(');
  if(a == std::string::npos) return "";
  size_t b = title.find_first_of(" )", a + 1);
  return b == std::string::npos ? "" : title.substr(a + 1, b - a - 1);
}

TEST(halt_title_keeps_the_code_in_parentheses) {
  // the old OSA's own bus halts (the fixture) read the same way
  int fixture_halts = 0;
  for(const auto &l : lines_of(fx("bus_lines.jsonl"))) {
    OJ j = OJ::parse(l);
    if(j["kind"] != "halt") continue;
    fixture_halts++;
    std::string c = code_in_parens(j["title"]);
    CHECK(c == "H11" || c == "T12");
  }
  CHECK(fixture_halts >= 1);
  auto halts_rss = [](const std::string &sym, const std::string &code, const std::string &resume_time) {
    return "<?xml version=\"1.0\" encoding=\"utf-8\"?><rss version=\"2.0\" xmlns:ndaq=\"http://www.nasdaqtrader.com/\"><channel>"   // public-endpoint: Nasdaq Trader (test)
           "<item><title>" + sym + "</title><ndaq:HaltDate>12/11/2026</ndaq:HaltDate><ndaq:HaltTime>10:01:02.123</ndaq:HaltTime>"
           "<ndaq:IssueSymbol>" + sym + "</ndaq:IssueSymbol><ndaq:IssueName>" + sym + " Inc</ndaq:IssueName><ndaq:Market>NASDAQ</ndaq:Market>"
           "<ndaq:ReasonCode>" + code + "</ndaq:ReasonCode><ndaq:ResumptionDate>" + (resume_time.empty() ? "" : "12/11/2026") +
           "</ndaq:ResumptionDate><ndaq:ResumptionTradeTime>" + resume_time + "</ndaq:ResumptionTradeTime></item></channel></rss>";
  };
  struct Case {
    std::string sym, code, resume, title;
  };
  std::vector<Case> cases = {
      {"ABCD", "H11", "", "ABCD trading halted (H11 regulatory concern)"},
      {"EFGH", "LUDP", "10:06:02", "EFGH trading halted (LUDP volatility pause (LULD)), resumed 12/11/2026 10:06:02 ET"},
      {"IJKL", "ZZ9", "", "IJKL trading halted (ZZ9)"},
  };
  Ts now = cal::from_et(cal::Date{2026, 12, 11}, 10 * 60 + 2);
  Request r;
  std::vector<Item> items;
  for(const Case &c : cases) {
    ParseResult p = make_source("nasdaq_halts")->parse(r, halts_rss(c.sym, c.code, c.resume), now);
    CHECK(p.ok && p.items.size() == 1);
    if(p.items.empty()) continue;
    CHECK_EQ(p.items[0].title, c.title);
    CHECK_EQ(code_in_parens(p.items[0].title), c.code);
    items.push_back(p.items[0]);
  }
  // through the store and the export: the bus line has "halt" in it and the same title
  std::string prod_root = osa_test::scratch("nc_halt_title"), st = prod_root + "/staging";
  Store store(prod_root);
  store.add(items, now);
  export_contract(prod_root, st, "", now);
  std::set<std::string> codes;
  for(const auto &l : lines_of(st + "/news/bus/events.jsonl")) {
    if(l.find("\"halt\"") == std::string::npos) continue;   // OTT's first filter
    OJ j = OJ::parse(l);
    if(j["kind"] != "halt") continue;
    codes.insert(code_in_parens(j["title"]));
  }
  CHECK(codes.count("H11"));   // a strong halt reaches the bus (weaker codes may not: the bus takes strong items only)
  for(const std::string &c : codes) CHECK(c == "H11" || c == "LUDP" || c == "ZZ9");
}

// a writer does not rewrite a file it did not change (readers judge freshness by the mtime): a second export with
// nothing new keeps the staging day file's and the bus file's mtimes
TEST(unchanged_file_keeps_its_mtime) {
  namespace fs = std::filesystem;
  std::string prod_root = osa_test::scratch("nc_mtime"), st = prod_root + "/staging";
  Store store(prod_root);
  Ts now = cal::from_et(cal::Date{2026, 12, 11}, 10 * 60);
  auto h = make_item("nasdaq_halts", "ABCD trading halted (H11 regulatory concern)", When::at(now - 120), {"ABCD"},
                     "https://example.invalid/halts", "Abcd Inc (NASDAQ)", "Nasdaq Trader", "halt", nullptr, now, OJ{{"reason", "H11"}, {"resumed", ""}});
  CHECK(h);
  store.add({*h}, now);
  ExportReport r = export_contract(prod_root, st, "", now);
  CHECK_EQ(r.lines, 1);
  CHECK_EQ(r.bus_events, 1);
  std::string day = st + "/db/news/store/2026-12-11/news.jsonl", bus = st + "/news/bus/events.jsonl";
  auto old = fs::file_time_type::clock::now() - std::chrono::hours(2);
  fs::last_write_time(day, old);
  fs::last_write_time(bus, old);
  ExportReport r2 = export_contract(prod_root, st, "", now + 60);
  CHECK_EQ(r2.lines, 0);
  CHECK_EQ(r2.bus_events, 0);
  CHECK(fs::last_write_time(day) == old);
  CHECK(fs::last_write_time(bus) == old);
}

TEST(contract_paths_are_old_osas_relative_paths) {
  std::string prod_root = osa_test::scratch("nc_paths");
  CHECK_EQ(staging_root(prod_root), prod_root + "/staging/osa_data");
  CHECK(staging_root(prod_root).find("/osa_data") != std::string::npos);
  CHECK(staging_root(prod_root).rfind(prod_root, 0) == 0);   // always under the osa_prod data root, never ~/osa_data
}

// A475: the macro calendar's releases reach the bus at their time, each once; a restart does not send one again
TEST(a475_macro_releases_are_sent_once_at_their_time) {
  std::string st = osa_test::scratch("nc_macro");
  std::vector<MacroEvent> all;
  std::vector<std::string> errs;
  CHECK(load_macro_calendar(J::parse(R"({"schema": "macro_calendar/1", "events": [
      {"date": "2026-12-10", "time": "08:30", "name": "CPI", "major": true},
      {"date": "2026-12-10", "time": "10:00", "name": "Existing home sales", "major": false}]})"), all, errs));
  Ts t = cal::from_et(cal::Date{2026, 12, 10}, 8 * 60 + 30);
  CHECK(macro_due(st, all, t - 1).empty());
  auto one = macro_due(st, all, t + 45);
  CHECK_EQ(one.size(), static_cast<size_t>(1));
  CHECK_EQ(one[0], std::string("CPI released 08:30 ET"));
  CHECK(macro_due(st, all, t + 105).empty());
  CHECK_EQ(macro_due(st, all, t + 90 * 60).size(), static_cast<size_t>(1));   // every type, not only the major ones
  std::string late = osa_test::scratch("nc_macro_late");
  CHECK(macro_due(late, all, t + 10 * 60).empty());   // ten minutes after it is no longer news
  auto lines = lines_of(st + "/news/bus/events.jsonl");
  CHECK_EQ(lines.size(), static_cast<size_t>(2));
  OJ j = OJ::parse(lines[0]);
  CHECK(j["kind"] == "macro" && j["symbols"].empty() && j["source"] == "macro_calendar");
  CHECK_EQ(static_cast<Ts>(j["ts"].get<double>()), t + 45);
}

TEST(a475_an_owner_event_is_one_bus_line_and_wakes) {
  std::string st = osa_test::scratch("nc_owner");
  BusEvent e;
  e.title = "ACME: contract award on the wire";
  e.symbols = {"ACME"};
  Ts now = cal::from_et(cal::Date{2026, 12, 10}, 11 * 60);
  std::string id = send_event(st, e, now);
  CHECK(!id.empty());
  auto lines = lines_of(st + "/news/bus/events.jsonl");
  CHECK_EQ(lines.size(), static_cast<size_t>(1));
  OJ j = OJ::parse(lines[0]);
  CHECK(j["id"] == id && j["kind"] == "manual" && j["source"] == "owner" && j["symbols"][0] == "ACME");
  std::string wake;
  CHECK(read_text(st + "/news/bus/wake", wake) && wake.find(id) != std::string::npos);
}

TEST_MAIN()
