// SPDX-License-Identifier: GPL-3.0-or-later
// osa export site (src/export/site_export.h): a scratch osa_prod data folder with hand-written journals is exported and
// compared field by field with a hand-written file; every key the site's PHP reads is present; no AI model name and
// no owner or core name reaches the file; the site rules fail closed; the repo's job entry and site config load.
#include <algorithm>
#include <cmath>
#include <fstream>
#include <set>
#include <sstream>

#include "calendar.h"
#include "hold_book.h"
#include "settings.h"
#include "site_export.h"
#include "trader_report.h"
#include "scheduler.h"
#include "test_main.h"

using namespace osa;
namespace fs = std::filesystem;

static void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path) << text;
}
static void core_from_repo(const std::string &prod_root, const std::string &name) {
  std::string t;
  read_text(std::string(OSA_BUILD_REPO) + "/cores/" + name + "/core.json", t);
  put(prod_root + "/cores/" + name + "/core.json", t);
}

static const char *SITE_CFG =
    R"({"show_ai": true, "ai_core": "ai_trader", "private_words": ["private_rules"],
        "code_names": {"public": "phobos", "private_rules": "rigel", "ai_trader": "deimos"}})";

// The scratch world. Prices in the journals are Px (1/10000 dollar). Hand calculation:
//
// public (the production rules core, $25,000):
//   12/10 AAA buy 100 @10.00; 50 sold @11.00 (t1): 50 x 1.00 = +50; 50 stopped @9.50: 50 x -0.50 = -25  -> +25
//         BBB buy 200 @5.00, flattened @4.70: 200 x -0.30 = -60
//         day realized 25 - 60 = -35, equity 25,000 - 35 = 24,965 (2 trades)
//   12/11 (today) CCC buy 100 @20.00, sold @21.00 (t1): +100
//         DDD buy 50 @8.00 at 10:20, still held: stop 7.60, target 1 9.00 (target 2 9.50 was cancelled); the last bar
//         close in inputs.jsonl is 8.40 -> unrealized 50 x 0.40 = +20, 20 / 400 = 5%
//   score: realized -35 + 100 = 65, equity 25,000 + 65 + 20 = 25,085, pnl 85, today 100 + 20 = 120,
//          closes 3 (AAA +25, BBB -60, CCC +100): wins 2, losses 1, win rate 66.7; entries 4 (with DDD);
//          max drawdown: peak 25,000 -> 24,965 = 35 (25,085 now is a new peak, no drop after it)
//   AAA: entry 10.00, exit (50 x 11 + 50 x 9.5) / 100 = 10.25, pnl_pct 25 / (10 x 100) = 2.5%, "target 1, then stop"
//   BBB: pnl_pct -60 / (5 x 200) = -6%; CCC: 100 / (20 x 100) = 5%
//   running: the manager's status (10:59, one minute old) lists public
//
// ai_trader (the AI core, $25,000):
//   12/10 EEE buy 10 @50.00, sold @52.00 (t1): +20, pnl_pct 20 / 500 = 4%; its plan reason names a private core ("private_rules
//         ..."), so it is published as "AI trade plan" (a later "placed" decision after the buy is not its reason)
//         FFF buy 20 @10.00, stopped @9.80: -4, pnl_pct -4 / 200 = -2%, reason "VWAP reclaim on rising volume"
//         day +16, equity 25,016; AI replies cost 1.25 + 0.75 = 2.00 -> net after AI 16 - 2 = 14
//         summary.json says 99 (wrong on purpose): the journal's 16 is used and a note says so
//   no day today: today_pnl 0; not in the manager's status: running false
//
// open_momentum has days but no code name (left out); private_rules has a code name but is not the production core.
// now = 2026-12-11 11:00 ET = 16:00 UTC (EST, UTC-5) = 1797004800
struct World {
  std::string prod_root;
  explicit World(const std::string &n) : prod_root(osa_test::scratch(n)) {
    put(prod_root + "/cores/registry.json", R"({"production": "public"})");
    for(const char *c : {"public", "ai_trader", "open_momentum", "private_rules"}) core_from_repo(prod_root, c);
    put(prod_root + "/etc/ocacore_site.json", SITE_CFG);
    std::string p10 = prod_root + "/cores/public/2026-12-10/";
    put(p10 + "journal.jsonl",
        R"({"type":"order","id":1,"symbol":"AAA","side":"BUY","otype":"LIMIT","qty":100,"limit":100000,"stop":0,"purpose":"entry","tag":"b1","risk_stop":95000,"placed":0,"time":"2026-12-10T09:39:00"}
{"type":"fill","id":1,"symbol":"AAA","side":"BUY","qty":100,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T09:40:00"}
{"type":"order","id":2,"symbol":"AAA","side":"SELL","otype":"STOP","qty":100,"limit":0,"stop":95000,"purpose":"stop","tag":"sl","risk_stop":0,"placed":0,"time":"2026-12-10T09:40:00"}
{"type":"order","id":3,"symbol":"AAA","side":"SELL","otype":"LIMIT","qty":50,"limit":110000,"stop":0,"purpose":"target","tag":"t1","risk_stop":0,"placed":0,"time":"2026-12-10T09:40:00"}
{"type":"fill","id":3,"symbol":"AAA","side":"SELL","qty":50,"price":110000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-10T10:00:00"}
{"type":"fill","id":2,"symbol":"AAA","side":"SELL","qty":50,"price":95000,"t":0,"purpose":"stop","tag":"sl","time":"2026-12-10T10:30:00"}
{"type":"refused","symbol":"ZZZ","side":"BUY","purpose":"entry","qty":10,"reason":"max_open_positions reached","time":"2026-12-10T10:40:00"}
{"type":"fill","id":4,"symbol":"BBB","side":"BUY","qty":200,"price":50000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T11:00:00"}
{"type":"fill","id":5,"symbol":"BBB","side":"SELL","qty":200,"price":47000,"t":0,"purpose":"flatten","tag":"flat","time":"2026-12-10T15:56:00"}
{"type":"snapshot","cash":249650000,"realized":-350000,"time":"2026-12-10T20:00:00"}
)");
    put(p10 + "summary.json", R"({"core":"public","day":"2026-12-10","realized":-35.0,"round_trips":2})");
    std::string p11 = prod_root + "/cores/public/2026-12-11/";
    put(p11 + "journal.jsonl",
        R"({"type":"fill","id":6,"symbol":"CCC","side":"BUY","qty":100,"price":200000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-11T09:50:00"}
{"type":"fill","id":7,"symbol":"CCC","side":"SELL","qty":100,"price":210000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-11T10:10:00"}
{"type":"order","id":8,"symbol":"DDD","side":"BUY","otype":"LIMIT","qty":50,"limit":80000,"stop":0,"purpose":"entry","tag":"b1","risk_stop":76000,"placed":0,"time":"2026-12-11T10:19:00"}
{"type":"fill","id":8,"symbol":"DDD","side":"BUY","qty":50,"price":80000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-11T10:20:00"}
{"type":"order","id":9,"symbol":"DDD","side":"SELL","otype":"STOP","qty":50,"limit":0,"stop":76000,"purpose":"stop","tag":"sl","risk_stop":0,"placed":0,"time":"2026-12-11T10:20:00"}
{"type":"order","id":10,"symbol":"DDD","side":"SELL","otype":"LIMIT","qty":25,"limit":90000,"stop":0,"purpose":"target","tag":"t1","risk_stop":0,"placed":0,"time":"2026-12-11T10:20:00"}
{"type":"order","id":11,"symbol":"DDD","side":"SELL","otype":"LIMIT","qty":25,"limit":95000,"stop":0,"purpose":"target","tag":"t2","risk_stop":0,"placed":0,"time":"2026-12-11T10:20:00"}
{"type":"cancel","id":11,"why":"test","time":"2026-12-11T10:30:00"}
)");
    put(p11 + "inputs.jsonl",
        R"({"type":"minute","m":640,"bars":[["DDD",0,82000,82000,82000,82000,100]],"rows":[]}
{"type":"minute","m":658,"bars":[["DDD",0,84000,84000,84000,84000,100],["CCC",0,1,1,1,1,1]],"rows":[]}
)");
    std::string a10 = prod_root + "/cores/ai_trader/2026-12-10/";
    put(a10 + "journal.jsonl",
        R"({"type":"fill","id":1,"symbol":"EEE","side":"BUY","qty":10,"price":500000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T09:45:00"}
{"type":"fill","id":2,"symbol":"EEE","side":"SELL","qty":10,"price":520000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-10T10:15:00"}
{"type":"fill","id":3,"symbol":"FFF","side":"BUY","qty":20,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T11:00:00"}
{"type":"fill","id":4,"symbol":"FFF","side":"SELL","qty":20,"price":98000,"t":0,"purpose":"stop","tag":"sl","time":"2026-12-10T11:30:00"}
)");
    put(a10 + "decisions.jsonl",
        R"({"symbol":"EEE","model":"ai_trader","result":"placed","why":"placed","reason":"private_rules sees a momentum breakout","time":"2026-12-10T09:44:00"}
{"symbol":"FFF","model":"ai_trader","result":"refused","why":"over max_risk_per_trade","reason":"too big","time":"2026-12-10T10:50:00"}
{"symbol":"FFF","model":"ai_trader","result":"placed","why":"placed","reason":"VWAP reclaim on rising volume","time":"2026-12-10T10:59:00"}
{"symbol":"EEE","model":"ai_trader","result":"placed","why":"placed","reason":"a later plan","time":"2026-12-10T12:00:00"}
)");
    put(a10 + "inputs.jsonl", R"({"type":"ai","t":1,"ok":true,"cost_usd":1.25}
{"type":"ai","t":2,"ok":true,"cost_usd":0.75}
)");
    put(a10 + "summary.json", R"({"realized": 99.0})");
    put(prod_root + "/cores/open_momentum/2026-12-10/journal.jsonl",
        R"({"type":"fill","id":1,"symbol":"OOO","side":"BUY","qty":1,"price":10000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-10T09:45:00"}
)");
    put(prod_root + "/var/manager_status.json", R"({"time":"2026-12-11T10:59:00","cores":{"public":{"day":"2026-12-11"}}})");
  }
};

static const Ts NOW = 1797004800;   // 2026-12-11T11:00:00 ET

static const char *EXPECTED = R"({
 "schema": "ocacore-site/1", "project": "osa", "generated_utc": "2026-12-11T16:00:00Z", "generated_epoch": 1797004800,
 "public_names": true, "show_ai": true,
 "cores": [
  {"key": "sip_rules", "label": "SIP Rule Based Trader", "code_name": "phobos", "model": "SIP", "kind": "rules",
   "mode": "virtual", "status": "active", "running": true,
   "description": "Fixed rules, no AI: trades the SIP day trade top 10 on a virtual account with an entry, a stop and targets on every trade, flat by the end of the day.",
   "currency": "USD", "starting_cash": 25000, "started": "2026-12-10T04:00:00", "link": "/stocks/sip/trader.php",
   "score": {"equity": 25085, "pnl": 85, "realized": 65, "unrealized": 20, "today_pnl": 120, "win_rate": 66.7,
             "wins": 2, "losses": 1, "closes": 3, "entries": 4, "max_drawdown": 35, "fees": 0},
   "days": [{"date": "2026-12-10", "equity": 24965, "pnl": -35, "realized": -35, "trades": 2}],
   "positions": [{"symbol": "DDD", "side": "long", "qty": 50, "entry": 8.0, "mark": 8.4, "stop": 7.6, "targets": [9.0],
                  "unrealized": 20, "unrealized_pct": 5.0, "opened": "2026-12-11T10:20:00"}],
   "trades": [
    {"symbol": "AAA", "side": "long", "qty": 100, "entry": 10.0, "exit": 10.25, "opened": "2026-12-10T09:40:00",
     "closed": "2026-12-10T10:30:00", "pnl": 25, "pnl_pct": 2.5, "reason": "SIP plan entry", "exit_reason": "target 1, then stop"},
    {"symbol": "BBB", "side": "long", "qty": 200, "entry": 5.0, "exit": 4.7, "opened": "2026-12-10T11:00:00",
     "closed": "2026-12-10T15:56:00", "pnl": -60, "pnl_pct": -6.0, "reason": "SIP plan entry", "exit_reason": "flatten"},
    {"symbol": "CCC", "side": "long", "qty": 100, "entry": 20.0, "exit": 21.0, "opened": "2026-12-11T09:50:00",
     "closed": "2026-12-11T10:10:00", "pnl": 100, "pnl_pct": 5.0, "reason": "SIP plan entry", "exit_reason": "target 1"}]},
  {"key": "sip_ai", "label": "SIP AI Trader", "code_name": "deimos", "model": "SIP", "kind": "ai",
   "mode": "virtual", "status": "active", "running": false,
   "description": "Fully AI, no fixed rules: plans its own day trades from the SIP stocks in play list, each with an entry, a stop and targets. Virtual account.",
   "currency": "USD", "starting_cash": 25000, "started": "2026-12-10T04:00:00", "link": "/stocks/",
   "score": {"equity": 25016, "pnl": 16, "realized": 16, "unrealized": 0, "today_pnl": 0, "win_rate": 50.0,
             "wins": 1, "losses": 1, "closes": 2, "entries": 2, "max_drawdown": 0, "fees": 0,
             "ai_cost": 2.0, "net_after_ai": 14.0},
   "days": [{"date": "2026-12-10", "equity": 25016, "pnl": 16, "realized": 16, "trades": 2}],
   "positions": [],
   "trades": [
    {"symbol": "EEE", "side": "long", "qty": 10, "entry": 50.0, "exit": 52.0, "opened": "2026-12-10T09:45:00",
     "closed": "2026-12-10T10:15:00", "pnl": 20, "pnl_pct": 4.0, "reason": "AI trade plan", "exit_reason": "target 1"},
    {"symbol": "FFF", "side": "long", "qty": 20, "entry": 10.0, "exit": 9.8, "opened": "2026-12-10T11:00:00",
     "closed": "2026-12-10T11:30:00", "pnl": -4, "pnl_pct": -2.0, "reason": "VWAP reclaim on rising volume",
     "exit_reason": "stop"}]}
 ]
})";

// every leaf as "path" -> value
static void flatten(const J &v, const std::string &at, std::map<std::string, J> &out) {
  if(v.is_object() && !v.empty()) {
    for(auto it = v.begin(); it != v.end(); ++it) flatten(it.value(), at + "." + it.key(), out);
  } else if(v.is_array() && !v.empty()) {
    for(size_t i = 0; i < v.size(); i++) flatten(v[i], at + "[" + std::to_string(i) + "]", out);
  } else {
    out[at] = v;
  }
}
static bool same(const J &a, const J &b) {
  if(a.is_number() && b.is_number()) return std::fabs(a.get<double>() - b.get<double>()) < 1e-9;
  return a == b;
}

TEST(golden_export_matches_the_hand_written_file) {
  World w("site_golden");
  SiteExport ex = build_site_export(w.prod_root, NOW);
  for(auto &e : ex.notes) std::cout << "note: " << e << "\n";
  CHECK(ex.ok);
  std::map<std::string, J> got, want;
  flatten(ex.doc, "", got);
  flatten(J::parse(EXPECTED), "", want);
  for(const auto &kv : want) {
    auto it = got.find(kv.first);
    if(it == got.end()) {
      std::cout << "missing " << kv.first << "\n";
      CHECK(false);
    } else if(!same(it->second, kv.second)) {
      std::cout << kv.first << ": got " << it->second.dump() << ", want " << kv.second.dump() << "\n";
      CHECK(false);
    }
  }
  for(const auto &kv : got)
    if(!want.count(kv.first)) {
      std::cout << "extra " << kv.first << " = " << kv.second.dump() << "\n";
      CHECK(false);
    }
  // the notes: open_momentum (no code name) left out, the AI day's wrong summary.json reported
  std::string all;
  for(auto &n : ex.notes) all += n + "\n";
  CHECK(all.find("summary.json realized 99.0 differs") != std::string::npos);
  CHECK(ex.doc["cores"].size() == 2u);
}

// The owner 12/15: "replay data should not be used as the data was already published". A core day folder with
// replay records (Session::set_origin: `osa replay` / run_day write "origin": "replay" on every journal and
// decisions record) is never published: not in osa_cores.json (trades, days, score, started), not on the trader page.
// public 2026-12-09: a replayed day with a +5,000 winner (journal marked); ai_trader 2026-12-09: a journal without the
// mark but its decisions.jsonl marked (the whole folder is a replay's). The export must be the golden file exactly.
TEST(replay_marked_days_are_never_published) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The keys php/ocacore_cores.php reads (ocacore_project, ocacore_clean_core / _score / _days / _positions / _trades,
// ocacore_core_summary) and php/ocacore_public_names.php (ocacore_public_osa, ocacore_osa_show_ai), with the kinds
// they accept. stocks/index.php and api/cores.php read the file only through those two.
TEST(export_has_every_key_the_site_reads) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(no_ai_model_or_owner_name_in_the_export) {
  World w("site_names");
  // one more AI day whose plan reason names a model and the owner: replaced, never published
  std::string a9 = w.prod_root + "/cores/ai_trader/2026-12-09/";
  put(a9 + "journal.jsonl",
      R"({"type":"fill","id":1,"symbol":"GGG","side":"BUY","qty":1,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-09T10:00:00"}
{"type":"fill","id":2,"symbol":"GGG","side":"SELL","qty":1,"price":100000,"t":0,"purpose":"exit","tag":"x","time":"2026-12-09T10:05:00"}
)");
  put(a9 + "decisions.jsonl",
      R"({"symbol":"GGG","result":"placed","reason":"private_rules's rule, as the private core agrees","time":"2026-12-09T09:59:00"}
)");
  SiteExport ex = build_site_export(w.prod_root, NOW);
  CHECK(ex.ok);
  std::string text = ex.doc.dump();
  for(char &ch : text) ch = static_cast<char>(std::tolower(static_cast<unsigned char>(ch)));
  for(const char *bad : {"private_rules", "open_momentum"})
    CHECK(text.find(bad) == std::string::npos);
  // the real core names are not in it either ("public" only inside the key "public_names")
  CHECK(text.find("\"public\"") == std::string::npos);
  CHECK(text.find("\"ai trade plan\"") != std::string::npos);
  CHECK(forbidden_text(ex.doc, {"private_rules", "public", "ai_trader"}).empty());
}

// A425: the prompts, the presets and the settings' names stay out of the public reasons
TEST(private_text_in_a_reason_is_replaced) {
  std::string d = osa_test::scratch("site_private");
  put(d + "/prompts/plan.md", "Always sell half of the shares at the first target, then trail the rest.");
  put(d + "/cores/x/core.json", R"({"settings":{"max_stop_pct":5.3,"stop":1},"description":"Buys only what the morning list has ranked in the first three rows."})");
  put(d + "/etc/core_presets/p.json", R"({"set":{"settings":{"secret_knob":1}}})");
  PrivateText p = load_private_text(d, d + "/prompts");
  CHECK(p.quoted("Plan: SELL half of the shares, at the first target; then wait"));
  CHECK(!p.quoted("sell half of the shares at the open"));       // 5 words
  CHECK(p.quoted("it buys only what the morning list has ranked"));
  CHECK_EQ(p.without_keys("stop tightened to 5.3% to meet max_stop_pct"), std::string("stop tightened to 5.3% to meet its limit"));
  CHECK_EQ(p.without_keys("Secret_Knob, stop"), std::string("its limit, stop"));
  // and through the export itself
  World w("site_private_export");
  std::string a9 = w.prod_root + "/cores/ai_trader/2026-12-09/";
  put(a9 + "journal.jsonl",
      R"({"type":"fill","id":1,"symbol":"GGG","side":"BUY","qty":1,"price":100000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-09T10:00:00"}
{"type":"fill","id":2,"symbol":"GGG","side":"SELL","qty":1,"price":100000,"t":0,"purpose":"exit","tag":"x","time":"2026-12-09T10:05:00"}
)");
  J c;
  CHECK(read_json(w.prod_root + "/cores/ai_trader/core.json", c) && c.contains("run_mode"));
  put(a9 + "decisions.jsonl",
      R"({"symbol":"GGG","result":"placed","reason":"size cut to meet run_mode","time":"2026-12-09T09:59:00"}
)");
  std::string text = build_site_export(w.prod_root, NOW).doc.dump();
  CHECK(text.find("run_mode") == std::string::npos);
  CHECK(text.find("size cut to meet its limit") != std::string::npos);
}

// A220 (the owner 12/22: "no AI names does not apply to the SIP, TAM, FAM tickers being traded or analyzed"): a
// stock whose company name holds an AI word is published with its ticker and its company name; the same word in our
// traders' text (a label, a description, a core name, a reason naming a model) is still caught.
TEST(ticker_and_company_names_are_stock_data_not_ai_names) {   // not in the public tree: it names AI model words, which this tree does not carry (see cpp/tests/README.md)
}

TEST(the_last_check_finds_names_anywhere_but_tickers) {
  J doc{{"cores", J::array({J{{"description", "a secret plan"}, {"symbol", "SECRET"}, {"label", "secret core"}}})}};
  std::vector<std::string> hits = forbidden_text(doc, {"secret"});
  CHECK_EQ(hits.size(), 2u);   // the description and the label (a private name); the ticker SECRET is not text
  CHECK(forbidden_text(J{{"public_names", true}, {"x", "the publications"}}, {"public"}).empty());   // whole words only
  CHECK(valid_code_name("deimos", {}) == "deimos");
  CHECK(valid_code_name("public", {"public"}).empty());
  CHECK(valid_code_name("-x", {}).empty());
  CHECK(valid_code_name("a-very-long-code-name-of-25", {}).empty());
}

TEST(site_rules_fail_closed) {
  // show_ai false: only the rule based trader, and the file says so (the site drops AI rows too)
  {
    World w("site_noai");
    put(w.prod_root + "/etc/ocacore_site.json", R"({"show_ai": false, "ai_core": "ai_trader", "code_names": {"public": "phobos", "ai_trader": "deimos"}})");
    SiteExport ex = build_site_export(w.prod_root, NOW);
    CHECK(ex.ok);
    CHECK(ex.doc["show_ai"] == false);
    CHECK_EQ(ex.doc["cores"].size(), 1u);
    CHECK(ex.doc["cores"][0]["key"] == "sip_rules");
  }
  // a code name that is a real core name: left out, never shown under the core's name
  {
    World w("site_badname");
    put(w.prod_root + "/etc/ocacore_site.json", R"({"ai_core": "ai_trader", "code_names": {"public": "open_momentum", "ai_trader": "public"}})");
    SiteExport ex = build_site_export(w.prod_root, NOW);
    CHECK(ex.ok);
    CHECK_EQ(ex.doc["cores"].size(), 0u);
  }
  // an AI production core is not published as the rule based trader
  {
    World w("site_aiprod");
    put(w.prod_root + "/cores/registry.json", R"({"production": "ai_trader"})");
    SiteExport ex = build_site_export(w.prod_root, NOW);
    CHECK(ex.ok);
    CHECK_EQ(ex.doc["cores"].size(), 0u);   // and not as the AI trader either: it is the production core
  }
  // a site config with an unknown key, or none: nothing is written
  {
    World w("site_badcfg");
    put(w.prod_root + "/etc/ocacore_site.json", R"({"show_ai": true, "code_name": {"public": "phobos"}})");
    SiteExport ex;
    std::string why;
    CHECK(!write_site_export(w.prod_root, NOW, "", ex, &why));
    CHECK(why.find("unknown key: code_name") != std::string::npos);
    CHECK(!fs::exists(site_export_path(w.prod_root)));
    fs::remove(w.prod_root + "/etc/ocacore_site.json");
    CHECK(!write_site_export(w.prod_root, NOW, "", ex, &why));
    CHECK(why.find("no site config") != std::string::npos);
  }
  // the manager's status 11 minutes old: not running
  {
    World w("site_stale");
    put(w.prod_root + "/var/manager_status.json", R"({"time":"2026-12-11T10:49:00","cores":{"public":{}}})");
    SiteExport ex = build_site_export(w.prod_root, NOW);
    CHECK(ex.doc["cores"][0]["running"] == false);
  }
  // A210: the AI core in the ai group manager's status (manager_ai_status.json), each file by its own age
  {
    World w("site_ai_group");
    CHECK(build_site_export(w.prod_root, NOW).doc["cores"][1]["running"] == false);
    put(w.prod_root + "/var/manager_ai_status.json", R"({"time":"2026-12-11T10:59:30","group":"ai","cores":{"ai_trader":{}}})");
    SiteExport ex = build_site_export(w.prod_root, NOW);
    CHECK(ex.doc["cores"][0]["running"] == true);
    CHECK(ex.doc["cores"][1]["running"] == true);
    put(w.prod_root + "/var/manager_ai_status.json", R"({"time":"2026-12-11T10:49:00","group":"ai","cores":{"ai_trader":{}}})");
    ex = build_site_export(w.prod_root, NOW);
    CHECK(ex.doc["cores"][0]["running"] == true);
    CHECK(ex.doc["cores"][1]["running"] == false);
  }
}

TEST(write_puts_one_file_in_the_staging_folder) {
  World w("site_write");
  SiteExport ex;
  std::string why;
  CHECK(write_site_export(w.prod_root, NOW, "", ex, &why));
  std::string p = site_export_path(w.prod_root);
  CHECK(p == w.prod_root + "/website/staging/ocacore/osa_cores.json");
  J back;
  CHECK(read_json(p, back));
  CHECK(back == ex.doc);
  int files = 0;
  for(const auto &e : fs::recursive_directory_iterator(w.prod_root + "/website")) files += e.is_regular_file() ? 1 : 0;
  CHECK_EQ(files, 1);   // no temp file left beside it
}

TEST(site_config_copy_for_ott_compare) {
  // file contract 37: OTT reads etc/ocacore_site.json under the osa data root; osa_prod keeps the config's own bytes at
  // <output root>/etc/ocacore_site.json (the staging root until the takeover, then the root etc/output_root.json names)
  World w("site_cfg_copy");
  SiteExport ex;
  std::string why, cfg, copy;
  CHECK(write_site_export(w.prod_root, NOW, "", ex, &why));
  CHECK_EQ(site_config_copy_path(w.prod_root), w.prod_root + "/staging/osa_data/etc/ocacore_site.json");
  CHECK(read_text(w.prod_root + "/etc/ocacore_site.json", cfg) && read_text(site_config_copy_path(w.prod_root), copy));
  CHECK(cfg == copy);
  J ott;
  CHECK(read_json(site_config_copy_path(w.prod_root), ott) && ott["code_names"]["public"] == "phobos");   // compare.cpp's read
  // a refused config is not copied (the copy keeps the last good one)
  put(w.prod_root + "/etc/ocacore_site.json", R"({"show_ai": true, "code_name": {"public": "phobos"}})");
  CHECK(!copy_site_config(w.prod_root, &why));
  CHECK(read_text(site_config_copy_path(w.prod_root), copy) && copy == cfg);
  // after the takeover the one config points the copy at the osa data root
  std::string osa = osa_test::scratch("site_cfg_copy_osa");
  put(w.prod_root + "/etc/output_root.json", "{\"schema\": \"output_root/1\", \"root\": \"" + osa + "\"}");
  put(w.prod_root + "/etc/ocacore_site.json", cfg);
  CHECK(copy_site_config(w.prod_root, &why));
  CHECK(read_text(osa + "/etc/ocacore_site.json", copy) && copy == cfg);
}

TEST(repo_site_config_and_job_entry) {
  J j;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/ocacore_site.json", j));
  SiteConfig sc;
  std::vector<std::string> e;
  CHECK(load_site_config(j, sc, e));
  CHECK(sc.ai_core == "ai_trader");
  CHECK(sc.code_names["public"] == "phobos");
  J jobs;
  CHECK(read_json(std::string(OSA_BUILD_REPO) + "/etc/jobs.json", jobs));
  std::vector<JobSpec> v;
  CHECK(load_jobs(jobs, v, e));
  bool found = false;
  for(const JobSpec &s : v)
    if(s.name == "site_export") {
      found = true;
      CHECK(!s.enabled);
      CHECK(s.command.size() == 3 && s.command[1] == "export" && s.command[2] == "site");
      // every 10 minutes 04:00-20:10 plus 20:40 (after the flatten): 98 + 1 runs on a full day
      cal::Date d;
      cal::parse_date("2026-12-11", d);
      CHECK_EQ(fire_minutes(s, d).size(), 99u);
    }
  CHECK(found);
}

// ---------------- the production trader page (file contract 40) ----------------
// the old OSA's structure (headings, table ids, column keys, numeric columns, classes, the sort script) is kept as
// fixtures/trader_page/old_osa_structure.json, read from the real page; the osa_prod page must match it (less the fill
// check table, which the old OSA also leaves out with no fills) and must never be empty.
static std::set<std::string> trader_window_classes() {
  return {"osa-wl",        "osa-wl-body",      "osa-wl-name",   "osa-wl-count",    "osa-wl-tools",  "osa-trader-sec",
          "osa-trader-day", "osa-trader-daylist", "osa-trader-daytools", "osa-trader-day-net", "osa-trader-day-r",
          "osa-trader-window", "osa-trader-window-note", "osa-win", "osa-win-short", "osa-win-long", "osa-old"};
}
static size_t count_of(const std::string &s, const std::string &what) {
  size_t n = 0;
  for(size_t i = s.find(what); i != std::string::npos; i = s.find(what, i + 1)) n++;
  return n;
}
static std::vector<std::string> all_of(const std::string &s, const std::string &open, const std::string &close) {
  std::vector<std::string> v;
  for(size_t i = s.find(open); i != std::string::npos; i = s.find(open, i + 1)) {
    size_t a = i + open.size(), b = s.find(close, a);
    if(b == std::string::npos) break;
    v.push_back(s.substr(a, b - a));
  }
  return v;
}

TEST(trader_page_for_the_production_core_matches_old_osa_structure) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(trader_page_is_never_empty) {
  // a production core with no days yet: every section is there, the tables say so
  std::string prod_root = osa_test::scratch("trader_page_empty");
  put(prod_root + "/cores/registry.json", R"({"production": "public"})");
  core_from_repo(prod_root, "public");
  TraderPage p;
  std::string why;
  CHECK(write_trader_page(prod_root, 1797004800, "", p, &why));
  CHECK(!p.html.empty());
  CHECK(p.html.find("No trades yet.") != std::string::npos);
  CHECK(p.html.find("id=\"osa-trader-days\"") != std::string::npos);
  // no production core: nothing is written (an old page stays; never an empty one)
  std::string v3 = osa_test::scratch("trader_page_none");
  put(v3 + "/cores/registry.json", R"({"production": ""})");
  CHECK(!write_trader_page(v3, 1797004800, "", p, &why));
  CHECK(!why.empty());
  CHECK(!fs::exists(trader_page_path(v3)));
}

// The day window: 70 trading days with one trade each. The per-day sections carry the last 60 (the default), the 30
// older of them carry osa-old (hidden by osa_sip.css until "Last 60 days" is picked); Since the start, the CSV rows
// and the headline count all 70. etc/trader_page.json and the options change the window; a bad file is the defaults.
static std::string window_world(const std::string &name, int ndays) {
  std::string prod_root = osa_test::scratch(name);
  put(prod_root + "/cores/registry.json", R"({"production": "public"})");
  core_from_repo(prod_root, "public");
  cal::Date d;
  cal::parse_date("2026-08-03", d);
  long z = cal::days_from_civil(d);
  for(int n = 0; n < ndays; z++) {
    cal::Date x = cal::civil_from_days(z);
    if(cal::weekday(x) == 0 || cal::weekday(x) == 6) continue;
    std::string day = cal::iso(x);
    // buy 100 @10.00 (planned stop 9.50: risk 50), sold @10.50 (+50, +1 R) on even days, @9.50 (-50, -1 R) on odd
    std::string sell = n % 2 == 0 ? "105000" : "95000";
    put(prod_root + "/cores/public/" + day + "/journal.jsonl",
        "{\"type\":\"order\",\"id\":1,\"symbol\":\"T" + std::to_string(n) + "\",\"side\":\"BUY\",\"otype\":\"LIMIT\",\"qty\":100,\"limit\":100000,"
        "\"stop\":0,\"purpose\":\"entry\",\"tag\":\"b1\",\"risk_stop\":95000,\"placed\":0,\"time\":\"" + day + "T09:39:00\"}\n"
        "{\"type\":\"fill\",\"id\":1,\"symbol\":\"T" + std::to_string(n) + "\",\"side\":\"BUY\",\"qty\":100,\"price\":100000,\"t\":0,"
        "\"purpose\":\"entry\",\"tag\":\"b1\",\"time\":\"" + day + "T09:40:00\"}\n"
        "{\"type\":\"fill\",\"id\":2,\"symbol\":\"T" + std::to_string(n) + "\",\"side\":\"SELL\",\"qty\":100,\"price\":" + sell + ",\"t\":0,"
        "\"purpose\":\"target\",\"tag\":\"t1\",\"time\":\"" + day + "T10:40:00\"}\n");
    n++;
  }
  return prod_root;
}

TEST(trader_page_shows_the_last_60_trading_days_and_totals_since_the_start) {
  std::string prod_root = window_world("trader_page_window", 70);
  TraderPage p = build_trader_page(prod_root, 1797004800);
  CHECK(p.ok);
  CHECK(p.notes.empty());
  const std::string &html = p.html;
  // totals: every one of the 70 days (35 wins of +50, 35 losses of -50: net 0)
  CHECK_EQ(p.days, 70);
  CHECK_EQ(p.trades, 70);
  CHECK_EQ(p.trade_rows.size(), size_t(70));
  CHECK_EQ(p.day_rows.size(), size_t(70));
  CHECK(html.find("<dt>Trading days</dt><dd>70</dd>") != std::string::npos);
  CHECK(html.find("<dt>Trades</dt><dd>70 (70 closed)</dd>") != std::string::npos);
  // the day blocks: at most 60, all collapsed (the newest too), 30 of them osa-old
  CHECK_EQ(count_of(html, "<details class=\"osa-wl osa-trader-day"), size_t(60));
  CHECK_EQ(count_of(html, "<details class=\"osa-wl osa-trader-day osa-old\""), size_t(30));
  CHECK(html.find(" open>") == std::string::npos);   // every day and section collapsed, the newest too
  CHECK(html.find("<details class=\"osa-wl osa-trader-day") != std::string::npos);
  std::string newest = p.day_rows.back()["Day"].get<std::string>(), oldest_kept = p.day_rows[10]["Day"].get<std::string>();
  CHECK(html.find("data-day=\"" + newest + "\"><summary>") != std::string::npos);
  CHECK(html.find("data-day=\"" + oldest_kept + "\"") != std::string::npos);
  CHECK(html.find("data-day=\"" + p.day_rows[9]["Day"].get<std::string>() + "\"") == std::string::npos);
  CHECK(html.find("id=\"osa-trader-trades-" + p.day_rows[9]["Day"].get<std::string>() + "\"") == std::string::npos);
  // the newest is day 69 (odd: a loss of 1 R)
  CHECK(html.find("1 trade, 0 wins / 1 loss</span><span class=\"osa-trader-day-net osa-down\">Net -50.00</span>"
                  "<span class=\"osa-trader-day-r\">Net -1.00 R</span>") != std::string::npos);
  // the day table: 60 rows, 30 osa-old
  size_t a = html.find("id=\"osa-trader-days\""), b = html.find("</table>", a);
  std::string dt = html.substr(a, b - a);
  CHECK_EQ(count_of(dt, "<tr"), size_t(61));   // the header row + 60
  CHECK_EQ(count_of(dt, "<tr class=\"osa-old\">"), size_t(30));
  // the 30 / 60 radios before the sections, the short window checked
  size_t r = html.find("<input type=\"radio\" class=\"osa-win osa-win-short\" name=\"osa-trader-window\" id=\"osa-trader-win-short\" checked>");
  CHECK(r != std::string::npos);
  CHECK(r < html.find("<h2>Week by week</h2>"));
  CHECK(html.find("<label for=\"osa-trader-win-short\">Last 30 days</label><label for=\"osa-trader-win-long\">Last 60 days</label>") !=
        std::string::npos);
  CHECK(html.find("Tables show the last 60 trading days; totals since the start.") != std::string::npos);
  // the options and etc/trader_page.json
  TraderPageOptions o;
  o.days = 10;
  o.shown = 5;
  TraderPage q = build_trader_page(prod_root, 1797004800, o);
  CHECK_EQ(count_of(q.html, "<details class=\"osa-wl osa-trader-day"), size_t(10));
  CHECK_EQ(count_of(q.html, "<details class=\"osa-wl osa-trader-day osa-old\""), size_t(5));
  put(prod_root + "/etc/trader_page.json", R"({"days": 20, "shown": 20})");
  q = build_trader_page(prod_root, 1797004800);
  CHECK_EQ(count_of(q.html, "<details class=\"osa-wl osa-trader-day"), size_t(20));
  CHECK(q.html.find("osa-win") == std::string::npos);   // nothing to pick between
  CHECK(q.html.find("Tables show the last 20 trading days") != std::string::npos);
  for(const char *bad : {R"({"days": 20, "shown": 30})", R"({"days": 0})", R"({"days": 60, "show": 30})", R"({"days": "60"})", "[1]"}) {
    put(prod_root + "/etc/trader_page.json", bad);
    TraderPageWindow w;
    std::string why;
    CHECK(!load_trader_page_window(prod_root, w, &why));
    CHECK_EQ(w.days, 60);
    CHECK_EQ(w.shown, 30);
    q = build_trader_page(prod_root, 1797004800);
    CHECK_EQ(q.notes.size(), size_t(1));
    CHECK_EQ(count_of(q.html, "<details class=\"osa-wl osa-trader-day"), size_t(60));
  }
  fs::remove(prod_root + "/etc/trader_page.json");
  // a short history: every day is kept, no window to pick
  std::string v3 = window_world("trader_page_window_short", 12);
  TraderPage s3 = build_trader_page(v3, 1797004800);
  CHECK_EQ(count_of(s3.html, "<details class=\"osa-wl osa-trader-day"), size_t(12));
  CHECK(s3.html.find("osa-old") == std::string::npos);
  CHECK(s3.html.find("osa-win") == std::string::npos);
}

// ---------------- every trader page file (osa report trader; the old OSA's osa_trader.sh report) ----------------
// fixtures/trader_page/old_osa_files_structure.json is read from the old OSA's real files of 2026-12-14 (osa_trader
// report --mode paper): the public copy's headings and tables, the standalone page around the fragment, the CSV
// headers and the headline JSON's keys, kinds and layout. The page itself is the one `osa export site` writes.
static std::vector<std::string> csv_header(const std::string &text) {
  std::vector<std::string> v;
  std::string line = text.substr(0, text.find('\n')), cell;
  std::stringstream ss(line);
  while(std::getline(ss, cell, ',')) v.push_back(cell);
  return v;
}
static size_t lines_of(const std::string &text) { return static_cast<size_t>(std::count(text.begin(), text.end(), '\n')); }

TEST(trader_report_writes_every_old_osa_file_field_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(trader_report_dry_run_names_halt_and_refusals) {
  World w("trader_report_modes");
  TraderReportOptions o;
  o.prod_data = w.prod_root;
  o.now = 1797004800;
  o.mode = "dry_run";
  o.core = "open_momentum";
  o.kill = "halted by the owner";
  o.public_copy = false;   // OSA_PUBLIC_FRAGMENTS=off
  TraderReportResult r = write_trader_report(o);
  CHECK(r.ok);
  CHECK_EQ(r.core, std::string("open_momentum"));
  std::string dir = w.prod_root + "/staging/osa_data/screeners/sip/trader/", head;
  for(const char *f : {"sip_trader_dry_run.inc.html", "sip_trader_dry_run.html", "sip_trader_dry_run_trades.csv",
                       "sip_trader_dry_run_days.csv", "sip_trader_dry_run.json"})
    CHECK(fs::exists(dir + f));
  CHECK(!fs::exists(dir + "sip_trader_dry_run_public.inc.html"));
  CHECK(!fs::exists(dir + "sip_trader.json"));
  CHECK(read_text(dir + "sip_trader_dry_run.json", head));
  CHECK(head.find("\"mode\": \"dry_run\"") != std::string::npos);
  CHECK(head.find("\"kill\": \"halted by the owner\"") != std::string::npos);
  CHECK_EQ(trader_report_name("paper"), std::string("sip_trader"));
  // an unknown mode, or no production core: nothing is written (old files stay; never an empty page)
  o.mode = "live";
  CHECK(!write_trader_report(o).ok);
  std::string v3 = osa_test::scratch("trader_report_none");
  put(v3 + "/cores/registry.json", R"({"production": ""})");
  TraderReportOptions n;
  n.prod_data = v3;
  n.now = 1797004800;
  TraderReportResult rn = write_trader_report(n);
  CHECK(!rn.ok);
  CHECK(!rn.error.empty());
  CHECK(!fs::exists(v3 + "/staging/osa_data/screeners/sip/trader"));
}

TEST(trader_report_job_is_in_the_repo_job_list) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A132-A134 over a real carried day (fixtures/carry_2026-12-16: an AI core's 12/16 journal and summary.json, read
// only from its data folder): the day started with 6 positions carried in from 12/15 and carried 6 out. CBRS (23 sh
// carried at 106.40) sold at 114.00 at t1: +174.80 against the carried cost (before: the sell was skipped, the
// export said 37.00 where the trader's own summary.json says 211.80). The carried-out positions count in the
// day's equity at the carry's last price: GENI -24.01, IRD 0, RLAY +94.60, RPD -7.14, SPWH -24.96, XLAB -46.875 =
// -8.385, so 25,000 + 211.80 - 8.385 = 25,203.415. Entries: the 3 opened that day (CBRS was an entry on 12/15).
static std::string carry_world(const std::string &name) {
  std::string prod_root = osa_test::scratch(name), t;
  put(prod_root + "/cores/registry.json", R"({"production": "public"})");
  for(const char *c : {"public", "ai_trader"}) core_from_repo(prod_root, c);
  put(prod_root + "/etc/ocacore_site.json", SITE_CFG);
  for(const char *f : {"journal.jsonl", "summary.json"}) {
    CHECK(read_text(std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/carry_2026-12-16/" + f, t));
    put(prod_root + "/cores/ai_trader/2026-12-16/" + f, t);
  }
  return prod_root;
}
static const Ts NOW17 = 1797004800 + 6 * 86400;   // 2026-12-17T11:00:00 ET

TEST(carried_positions_scored_as_the_traders_summary) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A404-A406: shorts, and an AI core that holds overnight (hand calculation, $25,000):
//   12/09 SSS short 100 @10.00 (risk stop 10.50), covered @9.00: +100. AAA bought 100 @20.00 at 10:00 ("gap and go"),
//         carried out at 21.00: +100 open, stop 19.00, targets 22.00 and 23.00. Equity 25,200.
//   12/10 AAA carried again at 20.50: +50 open. No trade: equity 25,150, the day -50 (realized 0).
//   12/11 (today) AAA carried in; TTT short 50 @8.00, still held, stop 8.40, target 7.00, last 7.60: +20 open.
//         The last AAA bar is 21.50: +150 open. Equity 25,000 + 100 + 150 + 20 = 25,270: today +120, not 170.
TEST(shorts_and_overnight_positions) {
  std::string prod_root = osa_test::scratch("site_shorts");
  put(prod_root + "/cores/registry.json", R"({"production": "public"})");
  for(const char *c : {"public", "ai_trader"}) core_from_repo(prod_root, c);
  put(prod_root + "/etc/ocacore_site.json", SITE_CFG);
  std::string c = prod_root + "/cores/ai_trader/";
  put(c + "2026-12-09/journal.jsonl",
      R"({"type":"order","id":1,"symbol":"SSS","side":"SHORT","otype":"LIMIT","qty":100,"limit":100000,"stop":0,"purpose":"entry","tag":"s1","risk_stop":105000,"placed":0,"time":"2026-12-09T09:39:00"}
{"type":"fill","id":1,"symbol":"SSS","side":"SHORT","qty":100,"price":100000,"t":0,"purpose":"entry","tag":"s1","time":"2026-12-09T09:40:00"}
{"type":"fill","id":2,"symbol":"SSS","side":"COVER","qty":100,"price":90000,"t":0,"purpose":"target","tag":"t1","time":"2026-12-09T10:40:00"}
{"type":"fill","id":3,"symbol":"AAA","side":"BUY","qty":100,"price":200000,"t":0,"purpose":"entry","tag":"b1","time":"2026-12-09T10:00:00"}
{"type":"carry_out","symbol":"AAA","qty":100,"cost":20000000,"realized":0,"last":210000,"from_day":"2026-12-09","plan":{"stop":190000,"t1":220000,"t2":230000},"time":"2026-12-09T20:00:00"}
)");
  put(c + "2026-12-09/decisions.jsonl", R"({"symbol":"AAA","result":"placed","reason":"gap and go","time":"2026-12-09T09:59:00"}
)");
  std::string carry = R"({"type":"carry_in","symbol":"AAA","qty":100,"cost":20000000,"realized":0,"last":210000,"from_day":"2026-12-09","plan":{"stop":190000,"t1":220000,"t2":230000},"time":"2026-12-10T04:00:00"}
)";
  put(c + "2026-12-10/journal.jsonl", carry +
      R"({"type":"carry_out","symbol":"AAA","qty":100,"cost":20000000,"realized":0,"last":205000,"from_day":"2026-12-10","plan":{"stop":190000,"t1":220000,"t2":230000},"time":"2026-12-10T20:00:00"}
)");
  auto ai_of = [&](Ts now) {
    SiteExport ex = build_site_export(prod_root, now);
    CHECK(ex.ok);
    for(const auto &n : ex.notes) CHECK(n.find("carry records say") == std::string::npos);
    for(const J &x : ex.doc["cores"])
      if(x["key"] == "sip_ai") return x;
    return J();
  };
  // before today's session: the carried position with its levels and its real entry time
  J a = ai_of(NOW);
  CHECK_EQ(a["days"][0]["pnl"].get<double>(), 200.0);
  CHECK_EQ(a["days"][0]["realized"].get<double>(), 100.0);
  CHECK_EQ(a["days"][1]["pnl"].get<double>(), -50.0);
  CHECK_EQ(a["days"][1]["equity"].get<double>(), 25150.0);
  CHECK_EQ(a["positions"].size(), 1u);
  CHECK_EQ(a["positions"][0]["stop"].get<double>(), 19.0);
  CHECK_EQ(a["positions"][0]["targets"], (J::array({22.0, 23.0})));
  CHECK_EQ(a["positions"][0]["opened"].get<std::string>(), std::string("2026-12-09T10:00:00"));
  CHECK_EQ(a["score"]["today_pnl"].get<double>(), 0.0);
  CHECK_EQ(a["score"]["entries"].get<int>(), 2);
  CHECK_EQ(a["trades"].size(), 1u);
  CHECK_EQ(a["trades"][0]["side"].get<std::string>(), std::string("short"));
  CHECK_EQ(a["trades"][0]["entry"].get<double>(), 10.0);
  CHECK_EQ(a["trades"][0]["exit"].get<double>(), 9.0);
  CHECK_EQ(a["trades"][0]["pnl"].get<double>(), 100.0);
  CHECK_EQ(a["trades"][0]["pnl_pct"].get<double>(), 10.0);
  // today: a short opened, the carried long marked at the last bar
  put(c + "2026-12-11/journal.jsonl", carry +
      R"({"type":"order","id":5,"symbol":"TTT","side":"SHORT","otype":"LIMIT","qty":50,"limit":80000,"stop":0,"purpose":"entry","tag":"s1","risk_stop":84000,"placed":0,"time":"2026-12-11T09:49:00"}
{"type":"fill","id":5,"symbol":"TTT","side":"SHORT","qty":50,"price":80000,"t":0,"purpose":"entry","tag":"s1","time":"2026-12-11T09:50:00"}
{"type":"order","id":6,"symbol":"TTT","side":"COVER","otype":"STOP","qty":50,"limit":0,"stop":84000,"purpose":"stop","tag":"sl","risk_stop":0,"placed":0,"time":"2026-12-11T09:50:00"}
{"type":"order","id":7,"symbol":"TTT","side":"COVER","otype":"LIMIT","qty":50,"limit":70000,"stop":0,"purpose":"target","tag":"t1","risk_stop":0,"placed":0,"time":"2026-12-11T09:50:00"}
)");
  put(c + "2026-12-11/inputs.jsonl", R"({"type":"minute","m":658,"bars":[["TTT",0,76000,76000,76000,76000,100],["AAA",0,215000,215000,215000,215000,1]],"rows":[]}
)");
  a = ai_of(NOW);
  CHECK_EQ(a["score"]["equity"].get<double>(), 25270.0);
  CHECK_EQ(a["score"]["unrealized"].get<double>(), 170.0);
  CHECK_EQ(a["score"]["today_pnl"].get<double>(), 120.0);   // before: 170, with the 50 of the days before
  CHECK_EQ(a["positions"].size(), 2u);
  J t = a["positions"][1];
  CHECK_EQ(t["side"].get<std::string>(), std::string("short"));
  CHECK_EQ(t["stop"].get<double>(), 8.4);
  CHECK_EQ(t["targets"], (J::array({7.0})));
  CHECK_EQ(t["unrealized"].get<double>(), 20.0);
  // the trader page: the short's sale is Avg_Sell and its cover Avg_Buy, its R known
  TraderPageOptions o;
  o.core = "ai_trader";
  TraderPage p = build_trader_page(prod_root, NOW, o);
  CHECK(p.ok);
  CHECK_EQ(p.trade_rows[0]["Avg_Sell"].get<double>(), 10.0);
  CHECK_EQ(p.trade_rows[0]["Avg_Buy"].get<double>(), 9.0);
  CHECK_EQ(p.day_rows[0]["Net"].get<double>(), 100.0);
}

// A short carried past its day end (12/25). Hand calculation, $25,000:
//   12/10 SSS short 100 @10.00, carried out at 10.40: -40 open, equity 24,960. Still shown before today's session.
//   12/11 covered at 10.60: -60 realized, equity 24,940, today -20.
TEST(a_carried_short_counts_open_then_closed) {
  std::string prod_root = osa_test::scratch("site_carried_short");
  put(prod_root + "/cores/registry.json", R"({"production": "public"})");
  for(const char *c : {"public", "ai_trader"}) core_from_repo(prod_root, c);
  put(prod_root + "/etc/ocacore_site.json", SITE_CFG);
  std::string c = prod_root + "/cores/ai_trader/";
  std::string rec = R"("symbol":"SSS","qty":100,"cost":10000000,"realized":0,"last":104000,"from_day":"2026-12-10","plan":{"exit":"next_bar"},"side":"short","held":25000000,)";
  put(c + "2026-12-10/journal.jsonl",
      R"({"type":"fill","id":1,"symbol":"SSS","side":"SHORT","qty":100,"price":100000,"t":0,"purpose":"entry","tag":"s1","time":"2026-12-10T09:40:00"}
{"type":"carry_out",)" + rec + R"("time":"2026-12-10T20:00:00"}
)");
  auto ai_of = [&]() {
    SiteExport ex = build_site_export(prod_root, NOW);
    CHECK(ex.ok);
    for(const auto &n : ex.notes) CHECK(n.find("carry records say") == std::string::npos && n.find("still held") == std::string::npos);
    for(const J &x : ex.doc["cores"])
      if(x["key"] == "sip_ai") return x;
    return J();
  };
  J a = ai_of();
  CHECK_EQ(a["days"][0]["equity"].get<double>(), 24960.0);
  CHECK_EQ(a["score"]["equity"].get<double>(), 24960.0);
  CHECK_EQ(a["positions"].size(), 1u);
  CHECK_EQ(a["positions"][0]["side"].get<std::string>(), std::string("short"));
  CHECK_EQ(a["positions"][0]["unrealized"].get<double>(), -40.0);
  put(c + "2026-12-11/journal.jsonl", "{\"type\":\"carry_in\"," + rec + R"("time":"2026-12-11T04:00:00"}
{"type":"fill","id":1,"symbol":"SSS","side":"COVER","qty":100,"price":106000,"t":0,"purpose":"flatten","tag":"carried","time":"2026-12-11T09:30:00"}
)");
  a = ai_of();
  CHECK_EQ(a["positions"].size(), 0u);
  CHECK_EQ(a["score"]["equity"].get<double>(), 24940.0);
  CHECK_EQ(a["score"]["today_pnl"].get<double>(), -20.0);
  CHECK_EQ(a["trades"].size(), 1u);
  CHECK_EQ(a["trades"][0]["side"].get<std::string>(), std::string("short"));
  CHECK_EQ(a["trades"][0]["pnl"].get<double>(), -60.0);
  CHECK_EQ(a["trades"][0]["opened"].get<std::string>(), std::string("2026-12-10T09:40:00"));
}

// A133: a $0.00 round trip is neither a win nor a loss (the scorecard's rule) in osa_cores.json and on the page
// A442: $25,000, two days at -250 and +100, then 57,500 put in on 12/11 and -825 that day. The days before keep their
// own equity, the deposit is no profit and no new peak, and the return is each day's over what the account held.
// (12/23: core.json's cash went from 25,000 to 82,500 and every past day was published at 82,500)
TEST(a442_a_deposit_leaves_the_past_days_and_is_no_profit) {
  std::string prod_root = osa_test::scratch("site_deposit");
  put(prod_root + "/cores/registry.json", R"({"production": "public"})");
  for(const char *c : {"public", "ai_trader"}) core_from_repo(prod_root, c);
  put(prod_root + "/etc/ocacore_site.json", SITE_CFG);
  J cj;
  CHECK(read_json(prod_root + "/cores/public/core.json", cj));
  auto trade = [&](const std::string &day, double out) {
    J a{{"type", "fill"}, {"id", 1}, {"symbol", "ZZZ"}, {"side", "BUY"}, {"qty", 100}, {"price", 100000}, {"t", 0}, {"purpose", "entry"},
        {"tag", "b1"}, {"time", day + "T09:40:00"}};
    J b = a;
    b["id"] = 2;
    b["side"] = "SELL";
    b["purpose"] = "exit";
    b["price"] = static_cast<long long>(out * 10000);
    b["time"] = day + "T10:40:00";
    put(prod_root + "/cores/public/" + day + "/journal.jsonl", a.dump() + "\n" + b.dump() + "\n");
  };
  trade("2026-12-09", 7.5);
  trade("2026-12-10", 11);
  trade("2026-12-11", 1.75);
  put(prod_root + "/cores/public/etc/cash_flows.json",
      R"({"schema": "cash_flows/1", "starting_cash": 25000, "flows": [{"day": "2026-12-11", "amount": 57500, "note": "a note for the owner"}]})");
  auto core = [&](SiteExport &ex) {
    for(const J &c : ex.doc["cores"])
      if(c["key"] == "sip_rules") return c;
    return J();
  };
  SiteExport ex = build_site_export(prod_root, NOW);   // 2026-12-11
  CHECK(ex.ok);
  J p = core(ex);
  CHECK(p.is_object());
  CHECK_EQ(p["days"].size(), 2u);
  CHECK_EQ(p["days"][0]["equity"].get<double>(), 24750.0);
  CHECK_EQ(p["days"][1]["equity"].get<double>(), 24850.0);
  CHECK_EQ(p["days"][1]["pnl"].get<double>(), 100.0);
  const J &s = p["score"];
  CHECK_EQ(s["equity"].get<double>(), 81525.0);        // 25,000 + 57,500 - 975
  CHECK_EQ(s["pnl"].get<double>(), -975.0);
  CHECK_EQ(s["today_pnl"].get<double>(), -825.0);
  CHECK_EQ(s["max_drawdown"].get<double>(), 975.0);    // the deposit hides nothing: the P&L's peak is the start
  // 0.99 x (1 + 100 / 24,750) x (1 - 825 / 82,350) = 0.98404
  CHECK_EQ(s["return_pct"].get<double>(), -1.6);
  CHECK_EQ(p["starting_cash"].get<double>(), 25000.0);
  CHECK_EQ(p["deposits"], J::parse(R"([{"date": "2026-12-11", "amount": 57500.0}])"));
  CHECK(ex.doc.dump().find("a note for") == std::string::npos);   // the note stays private
  // a record that cannot be read is said, and the export goes on with the core's cash
  put(prod_root + "/cores/public/etc/cash_flows.json", "{broken");
  SiteExport bad = build_site_export(prod_root, NOW);
  CHECK(bad.ok);
  std::string notes;
  for(auto &n : bad.notes) notes += n + "\n";
  CHECK(notes.find("cash_flows.json not used") != std::string::npos);
}

TEST(zero_trade_is_neither_win_nor_loss) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A208: the TAM / FAM rows the old OSA published (tam_rules, fam_rules: the production core's hold books under its code
// name) from osa_prod's hold cores. The fixture (cpp/tests/fixtures/site_hold_2026-12-21) is a read-only copy of the
// production hold cores' book.json and journal.jsonl after the 12/21 morning step, and two of the old OSA's own rows
// (its last file, 12/19 01:40 UTC, cut to two days, positions and trades) for the shape. Hand checks from the book:
//   tam_public: cash 30,232.76 + 8 positions at their last close 20,176.21 = equity 50,408.97 (the book's summary);
//     the evening equity records 12/15-12/18 are the days (49,612.41 ... 50,205.54), today_pnl 50,408.97 - 50,205.54
//     = 203.43; max drawdown 50,000 - 49,612.41 = 387.59; one closed hold that bought shares: COST, 3 shares,
//     invested 3,089.38 -> entry 1,029.79, sold for 3,031.08 -> exit 1,010.36, pnl -58.30, -58.30 / 3,089.38 = -1.89%,
//     the model's sell signal as its exit reason (clipped at 80); entries 8 + 1
//   ALC (the first position by plan id): 33 @ 73.55 (the 09:40:20 fill), mark 76.0902, stop 62.45, the plan's
//     targets 78.44 / 81.99 / 87.26, unrealized 33 x 2.5402 = 83.83, 3.45%
//   fam_public: equity 101,734.34, 10 positions, no closed hold with shares, win_rate null
static const Ts HOLD_NOW = 1797872400;   // 2026-12-21T12:00:00 ET

static std::string hold_world(const std::string &n, const std::string &production = "public") {
  std::string prod_root = osa_test::scratch(n);
  std::string fx = std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/site_hold_2026-12-21";
  put(prod_root + "/cores/registry.json", "{\"production\": \"" + production + "\"}");
  for(const char *c : {"public", "private_rules", "ai_trader"}) core_from_repo(prod_root, c);
  put(prod_root + "/etc/ocacore_site.json", SITE_CFG);
  for(const char *c : {"tam_public", "fam_public"})
    for(const char *f : {"core.json", "hold/book.json", "hold/journal.jsonl"}) {
      std::string t;
      CHECK(read_text(fx + "/" + c + "/" + f, t));
      put(prod_root + "/cores/" + c + "/" + f, t);
    }
  return prod_root;
}
static const J *row(const J &doc, const std::string &key) {
  for(const J &c : doc["cores"])
    if(c["key"] == key) return &c;
  return nullptr;
}
static std::set<std::string> keys_of(const J &o) {
  std::set<std::string> k;
  for(auto it = o.begin(); it != o.end(); ++it) k.insert(it.key());
  return k;
}
static bool near(const J &v, double want) { return v.is_number() && std::fabs(v.get<double>() - want) < 0.011; }

TEST(hold_rows_from_the_production_hold_cores_match_old_osa) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(hold_rows_follow_the_production_core_and_fail_closed) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A223: the AI hold traders (the old OSA's tam_ai / fam_ai rows): the hold_ai cores tam_ai / fam_ai under the AI core's
// code name (deimos), only with show_ai on, after the four rows of before. Clean start: a fresh book is its starting
// cash, no position, no trade. Fail closed: not hold_ai, the other book, not virtual, no book, no code name for the
// AI core, the AI core being the production core: left out with a note. No AI model, owner or core name in the file.
static std::string ai_hold_world(const std::string &n) {
  std::string prod_root = hold_world(n);
  for(const char *c : {"tam_ai", "fam_ai"}) {
    core_from_repo(prod_root, c);
    CoreConfig cfg;
    std::vector<std::string> e;
    CHECK(load_core_file(prod_root + "/cores/" + c + "/core.json", cfg, e));
    put(prod_root + "/cores/" + c + "/hold/book.json", HoldBook(cfg.hold).to_json().dump());   // a clean book
  }
  return prod_root;
}

TEST(ai_hold_rows_under_the_ai_code_name_only_with_show_ai) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(ai_hold_rows_fail_closed) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A492: the session of a trade follows the day's own close
TEST(a492_a_trade_after_an_early_close_is_after_hours) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
