// SPDX-License-Identifier: GPL-3.0-or-later
// osa_services news backcheck (src/data/news/news_backcheck.h), recorded answers only (no network): a source asked
// again for a window finds every item osa_prod stored (by item id or source id) and names the ones it did not, with the
// latency; a source that does not answer is unchecked; the e-mail source is re-read read only from its mailboxes and
// the processed mailbox; the volume check against the old OSA's store flags a source more than 50% below; --live is
// refused without the feeds owner before any fetch.
#include <algorithm>
#include <fstream>
#include <iostream>
#include <set>
#include <sstream>
#include <thread>

#include "news_backcheck.h"
#include "news_fetch_live.h"
#include "news_service.h"
#include "test_main.h"

using namespace osa;
using namespace osa::news;
namespace fs = std::filesystem;

static NoKeys nokeys;
static std::string fx() { return std::string(OSA_BUILD_REPO) + "/tests/fixtures/news/replay_2026-12-11"; }
static void put(const std::string &path, const std::string &text) {
  fs::create_directories(fs::path(path).parent_path());
  std::ofstream(path) << text;
}
static std::string body(const std::string &f) {
  std::string t;
  read_text(fx() + "/bodies/" + f, t);
  return t;
}
static const char *EMPTY_RSS = "<?xml version=\"1.0\"?><rss version=\"2.0\"><channel><title>x</title></channel></rss>";

// a recorded dir for the wires: PR Newswire answers with `pr`, the other two feeds with nothing
static std::string wires_dir(const std::string &name, const std::string &pr) {
  std::string d = osa_test::scratch(name);
  put(d + "/bodies/pr.xml", body(pr));
  put(d + "/bodies/empty.xml", EMPTY_RSS);
  put(d + "/index.jsonl",
      "{\"t\": 1, \"source\": \"wires\", \"label\": \"PR Newswire\", \"status\": 200, \"body\": \"bodies/pr.xml\"}\n"
      "{\"t\": 1, \"source\": \"wires\", \"label\": \"Business Wire\", \"status\": 200, \"body\": \"bodies/empty.xml\"}\n"
      "{\"t\": 1, \"source\": \"wires\", \"label\": \"GlobeNewswire\", \"status\": 200, \"body\": \"bodies/empty.xml\"}\n");
  return d;
}
// osa_prod's store after one poll of PR Newswire answered with `f` at t
static void stored(const std::string &prod_root, const std::string &f, Ts t) {
  auto src = make_source("wires");
  Store store(prod_root, 3650);
  Request req = src->requests({}, 0, t)[0];
  apply_response(*src, req, Response{200, body(f), ""}, store, prod_root, t);
}
static std::vector<Item> answered(const std::string &f, Ts t) {
  auto src = make_source("wires");
  Request req = src->requests({}, 0, t)[0];
  return src->parse(req, body(f), t).items;
}

TEST(backcheck_finds_every_stored_item_and_the_latency) {
  std::string prod_root = osa_test::scratch("bc_all");
  Ts t = 1796969999;   // the recorded answer's time
  stored(prod_root, "00014_wires.xml", t);
  std::vector<Item> items = answered("00014_wires.xml", t);
  CHECK(!items.empty());
  Ts from = items[0].time, to = items[0].time;
  for(const Item &i : items) from = std::min(from, i.time), to = std::max(to, i.time);
  auto src = make_source("wires");
  RecordedFetcher f(wires_dir("bc_all_rec", "00014_wires.xml"));
  CHECK(f.ok());
  Store store(prod_root, 3650);
  BackcheckSource s = backcheck_source(*src, f, store, {}, from, to);
  CHECK(s.checked);
  CHECK_EQ(s.requests, 3);
  CHECK(s.in_window > 0);
  CHECK_EQ(s.missing.size(), size_t(0));
  CHECK_EQ(s.latency.size(), static_cast<size_t>(s.in_window));
  for(long l : s.latency) CHECK(l >= 0 && l <= t - from);   // first seen at the poll, published before it
  CHECK(s.oldest == from);
}

TEST(backcheck_names_the_missing_items_with_their_keys) {
  // osa_prod stored only the first answer; the provider's later answer holds items osa_prod never saw
  std::string prod_root = osa_test::scratch("bc_missing");
  stored(prod_root, "00014_wires.xml", 1796969999);
  Ts t2 = 1796981639;
  std::vector<Item> later = answered("00017_wires.xml", t2), first = answered("00014_wires.xml", 1796969999);
  std::set<std::string> have;
  for(const Item &i : first) have.insert(i.id);
  Ts from = later[0].time, to = later[0].time;
  for(const Item &i : later) from = std::min(from, i.time), to = std::max(to, i.time);
  std::set<std::string> want;
  for(const Item &i : later)
    if(!have.count(i.id)) want.insert(i.id);
  CHECK(!want.empty());
  auto src = make_source("wires");
  RecordedFetcher f(wires_dir("bc_missing_rec", "00017_wires.xml"));
  Store store(prod_root, 3650);
  BackcheckSource s = backcheck_source(*src, f, store, {}, from, to);
  CHECK(s.checked);
  std::set<std::string> got;
  for(const J &m : s.missing) {
    got.insert(m["id"].get<std::string>());
    CHECK_EQ(m["api"].get<std::string>(), std::string("wires"));
    CHECK(!m["title"].get<std::string>().empty() && !m["time"].get<std::string>().empty());
  }
  CHECK(got == want);
  CHECK_EQ(s.in_window, static_cast<int>(s.missing.size() + s.latency.size()));
  // the report: FAIL with the keys, and the JSON pass flag
  BackcheckReport r;
  r.from = from;
  r.to = to;
  r.sources.push_back(s);
  r.missing = static_cast<int>(s.missing.size());
  CHECK(!backcheck_json(r)["pass"].get<bool>());
  CHECK(backcheck_text(r).find("missing wires " + *want.begin()) != std::string::npos);
}

TEST(backcheck_finds_an_item_by_its_source_id) {
  // the provider answers an item again with a changed title (a new item id): osa_prod has it under its source id
  std::string prod_root = osa_test::scratch("bc_sid");
  Store store(prod_root, 3650);
  Item a;
  a.id = "aaaaaaaaaaaaaaaa";
  a.api = "sec";
  a.source_id = "0001234567-26-000001";
  a.title = "8-K filed";
  a.symbols = {"ABC"};
  a.time = 1796990000;
  a.fetched = 1796990060;
  a.kind = "filing";
  store.add({a}, 1796990060);
  Item b = a;
  b.id = "bbbbbbbbbbbbbbbb";
  b.title = "8-K filed (amended title)";
  BackcheckSource s;
  backcheck_items(s, {b}, store, a.time - 10, a.time + 10);
  CHECK_EQ(s.in_window, 1);
  CHECK_EQ(s.missing.size(), size_t(0));
  CHECK_EQ(s.latency.size(), size_t(1));
  CHECK_EQ(s.latency[0], 60L);
  // an item outside the window is not checked
  BackcheckSource o;
  backcheck_items(o, {b}, store, a.time + 1, a.time + 10);
  CHECK_EQ(o.in_window, 0);
}

TEST(a_source_that_does_not_answer_is_unchecked) {
  std::string prod_root = osa_test::scratch("bc_unchecked");
  std::string d = osa_test::scratch("bc_unchecked_rec");
  put(d + "/index.jsonl", "{\"t\": 1, \"source\": \"wires\", \"label\": \"PR Newswire\", \"status\": 403, \"body\": \"\"}\n");
  auto src = make_source("wires");
  RecordedFetcher f(d);
  Store store(prod_root, 3650);
  BackcheckSource s = backcheck_source(*src, f, store, {}, 1796960000, 1796990000);
  CHECK(!s.checked);
  CHECK_EQ(s.failed, 3);   // 403, and no recorded answer for the two others
  CHECK(s.error.find("HTTP 403") != std::string::npos);
}

TEST(backcheck_covers_benzinga) {
  // benzinga (paid, ported 12/15) is asked again like every source of the chain: its canned answer stored once,
  // then the back-check finds every item, and names the one osa_prod lost
  std::string bz;
  CHECK(read_text(std::string(OSA_BUILD_REPO) + "/tests/fixtures/news/benzinga/news.json", bz));
  CHECK(std::find(source_names().begin(), source_names().end(), "benzinga") != source_names().end());
  std::string d = osa_test::scratch("bc_bz_rec");
  put(d + "/bodies/bz.json", bz);
  put(d + "/index.jsonl", "{\"t\": 1, \"source\": \"benzinga\", \"label\": \"benzinga_news\", \"status\": 200, \"body\": \"bodies/bz.json\"}\n");
  auto src = make_source("benzinga");
  Ts t = 1797003000;   // 2026-12-11 10:30 ET
  std::vector<std::string> watch = {"ABCD", "EFGH", "IJKL"};
  Request req = src->requests(watch, t - 86400, t)[0];
  std::vector<Item> items = src->parse(req, bz, t).items;
  CHECK_EQ(items.size(), size_t(3));
  Ts from = t, to = 0;
  for(const Item &i : items) from = std::min(from, i.time), to = std::max(to, i.time);
  std::string prod_root = osa_test::scratch("bc_bz");
  {
    Store store(prod_root, 3650);
    std::vector<Item> kept(items.begin(), items.end() - 1);
    store.add(kept, t);
  }
  RecordedFetcher f(d);
  CHECK(f.ok());
  Store store(prod_root, 3650);
  BackcheckSource s = backcheck_source(*src, f, store, watch, from, to);
  CHECK(s.checked);
  CHECK_EQ(s.requests, 1);
  CHECK_EQ(s.in_window, 3);
  CHECK_EQ(s.missing.size(), size_t(1));
  CHECK_EQ(s.latency.size(), size_t(2));
  // the CLI asks it too (recorded answers; --sources benzinga): one missing item is exit 1
  put(prod_root + "/watch.json", "{\"symbols\": {\"ABCD\": {}, \"EFGH\": {}, \"IJKL\": {}}}");
  std::map<std::string, std::string> opt = {{"--from", std::to_string(from)}, {"--to", std::to_string(to)}, {"--recorded", d},
                                            {"--sources", "benzinga"}, {"--json", "1"}};
  CHECK_EQ(backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/watch.json", opt, nokeys), 1);
}

TEST(volume_vs_flags_a_source_more_than_half_below) {
  std::string prod_root = osa_test::scratch("bc_vol");
  std::string osa = osa_test::scratch("bc_vol_osa");
  stored(prod_root, "00014_wires.xml", 1796969999);
  Store store(prod_root, 3650);
  std::vector<Item> items = store.day_items("2026-12-11");
  CHECK(!items.empty());
  Ts from = items[0].time, to = items[0].time;
  for(const Item &i : items) from = std::min(from, i.time), to = std::max(to, i.time);
  // the old OSA's store on the same day: the same items, plus as many again under other ids (osa_prod has half: not flagged),
  // plus finviz items osa_prod has none of (flagged)
  std::string lines;
  for(const Item &i : items) {
    lines += to_line(i) + "\n";
    Item c = i;
    c.id = "c" + i.id.substr(1);
    c.title = "copy " + i.title;
    lines += to_line(c) + "\n";
    Item fv = i;
    fv.id = "f" + i.id.substr(1);
    fv.api = "finviz";
    fv.apis = {"finviz"};
    lines += to_line(fv) + "\n";
  }
  put(osa + "/db/news/store/2026-12-11/news.jsonl", lines);
  std::string why;
  std::vector<VolumeRow> rows = volume_vs(store, osa, "2026-12-11", from, to, &why);
  CHECK(why.empty());
  CHECK_EQ(rows.size(), size_t(2));
  for(const VolumeRow &r : rows) {
    if(r.api == "wires") {
      CHECK_EQ(r.old_osa, 2 * r.osa);
      CHECK(!r.flagged);
    } else {
      CHECK_EQ(r.api, std::string("finviz"));
      CHECK_EQ(r.osa, 0);
      CHECK(r.flagged);
    }
  }
  // a week later, the same clock window: the old OSA's day is read at the same ET minutes
  rows = volume_vs(store, osa, "2026-12-04", from, to, &why);
  CHECK(!why.empty());   // no store file that day
}

TEST(live_backcheck_is_refused_without_the_feeds_owner) {
  std::string prod_root = osa_test::scratch("bc_live");
  std::map<std::string, std::string> opt = {{"--from", "1796960000"}, {"--to", "1796990000"}, {"--live", "1"}};
  CHECK_EQ(backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/none.json", opt, nokeys), 2);
  std::map<std::string, std::string> none = {{"--from", "1796960000"}, {"--to", "1796990000"}};
  CHECK_EQ(backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/none.json", none, nokeys), 64);
  std::map<std::string, std::string> bad = {{"--from", "1796990000"}, {"--to", "1796960000"}, {"--recorded", prod_root}};
  CHECK_EQ(backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/none.json", bad, nokeys), 64);
}

TEST(recorded_backcheck_of_every_source_exits_1_when_one_is_unchecked) {
  // only the wires are recorded: every other source (and the e-mail source, no recorded mailbox) is unchecked
  std::string prod_root = osa_test::scratch("bc_cli");
  stored(prod_root, "00014_wires.xml", 1796969999);
  std::string rec = wires_dir("bc_cli_rec", "00014_wires.xml");
  std::map<std::string, std::string> opt = {{"--from", "2026-12-11T00:00"}, {"--to", "2026-12-11T23:59"}, {"--recorded", rec},
                                            {"--sources", "wires"}};
  CHECK_EQ(backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/none.json", opt, nokeys), 0);
  opt.erase("--sources");
  CHECK_EQ(backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/none.json", opt, nokeys), 1);
}

TEST(email_backcheck_reads_the_processed_mailbox_read_only) {
  // every message already handled (moved to the processed mailbox): the back-check still finds them all there
  std::string FX = std::string(OSA_BUILD_REPO) + "/tests/fixtures/news/email";
  OJ exp = OJ::parse([&] { std::string t; read_text(FX + "/expected.json", t); return t; }());
  std::string prod_root = osa_test::scratch("bc_email");
  std::string rec = osa_test::scratch("bc_email_rec");
  std::string st;
  read_text(FX + "/api_settings.json", st);
  put(prod_root + "/news/email/api_settings.json", st);
  put(rec + "/index.jsonl", "{\"t\": 1, \"source\": \"none\", \"label\": \"\", \"status\": 200, \"body\": \"\"}\n");
  std::vector<Item> want;
  unsigned n = 0;
  for(const OJ &c : exp["cases"]) {
    fs::create_directories(rec + "/email/OSA/processed_news");
    fs::copy_file(FX + "/" + c["file"].get<std::string>(), rec + "/email/OSA/processed_news/" + std::to_string(++n) + ".eml");
    Item i;
    if(c["item"].is_object() && from_line(c["item"].dump(), i)) want.push_back(i);
  }
  for(const char *b : {"Benzinga_Alerts", "Wallstreet Bets", "INBOX"}) fs::create_directories(rec + "/email/" + b);   // emptied
  CHECK_EQ(want.size(), size_t(14));
  Ts from = want[0].time, to = want[0].time;
  for(const Item &i : want) from = std::min(from, i.time), to = std::max(to, i.time);
  Item dropped = want.back();
  want.pop_back();
  {
    Store store(prod_root, 3650);
    store.add(want, to + 60);
  }
  std::map<std::string, std::string> opt = {{"--from", std::to_string(from)}, {"--to", std::to_string(to)}, {"--recorded", rec},
                                            {"--sources", "email"}, {"--json", "1"}};
  std::ostringstream cap;
  std::streambuf *old = std::cout.rdbuf(cap.rdbuf());
  int rc = backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/none.json", opt, nokeys);
  std::cout.rdbuf(old);
  J out = J::parse(cap.str());
  CHECK_EQ(rc, 1);
  CHECK_EQ(out["sources"].size(), size_t(1));
  const J &e = out["sources"][0];
  CHECK_EQ(e["source"].get<std::string>(), std::string("email"));
  CHECK(e["checked"].get<bool>());
  CHECK_EQ(e["in_window"].get<int>(), 14);
  CHECK_EQ(e["missing_count"].get<size_t>(), size_t(1));
  CHECK_EQ(e["missing"][0]["id"].get<std::string>(), dropped.id);
  CHECK(!fs::exists(prod_root + "/news/backcheck/email_spool"));
  // nothing in the recorded mailbox was moved or marked
  int left = 0;
  for(const auto &f : fs::directory_iterator(rec + "/email/OSA/processed_news")) left += f.path().extension() == ".eml";
  CHECK_EQ(left, 17);
}

// ---- the back-check never hangs (12/15: the live run hung 30+ minutes on a CDN connection) ----
namespace {
struct Sleeper : Fetcher {   // a provider that answers nothing and takes sleep_s per request
  double sleep_s = 0.4;
  std::vector<int> timeouts;
  Response get(const Request &r) override {
    timeouts.push_back(r.timeout_sec);
    std::this_thread::sleep_for(std::chrono::duration<double>(sleep_s));
    return Response{0, "", "no answer"};
  }
};
}  // namespace

TEST(backcheck_source_timeout_and_deadline_cut_a_hanging_source) {
  std::string prod_root = osa_test::scratch("bc_hang");
  Store store(prod_root, 3650);
  std::vector<std::string> watch;
  for(int i = 0; i < 40; i++) watch.push_back("S" + std::to_string(100 + i));
  auto src = make_source("nasdaq");   // 40 per-symbol requests
  Sleeper f;
  BackcheckLimits lim;
  lim.source_timeout_sec = 1;
  auto t0 = std::chrono::steady_clock::now();
  BackcheckSource b = backcheck_source(*src, f, store, watch, 1796960000, 1796990000, lim);
  double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  CHECK(took < 4);
  CHECK(!b.checked);
  CHECK(b.error.find("source timeout 1 s reached after") == 0);
  CHECK(b.requests >= 1 && b.requests <= 4);
  for(int t : f.timeouts) CHECK(t >= 1 && t <= 10);   // each request's own limit: the source's 10 s, cut to the budget left
  // the whole run's deadline: a second source after it has no time left at all
  BackcheckLimits all;
  all.deadline_sec = 1;
  all.start = std::chrono::steady_clock::now() - std::chrono::seconds(2);
  Sleeper g;
  BackcheckSource c = backcheck_source(*make_source("finnhub"), g, store, watch, 1796960000, 1796990000, all);
  CHECK(g.timeouts.empty());
  CHECK(!c.checked && c.error.find("back-check deadline 1 s reached after 0 of") == 0);
  // the defaults: 20 s a request, 120 s a source, 480 s in all (under the takeover's 600 s timeout)
  BackcheckLimits d;
  CHECK(d.request_timeout_sec == 20 && d.source_timeout_sec == 120 && d.deadline_sec == 480);
  std::map<std::string, std::string> bad = {{"--from", "1796960000"}, {"--to", "1796990000"}, {"--recorded", prod_root}, {"--deadline", "0"}};
  CHECK_EQ(backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/none.json", bad, nokeys), 64);
}

TEST(backcheck_skips_a_backup_only_source_that_did_not_run) {
  std::string prod_root = osa_test::scratch("bc_backup");
  std::string rec = osa_test::scratch("bc_backup_rec");
  put(rec + "/index.jsonl", "{\"t\": 1, \"source\": \"none\", \"label\": \"\", \"status\": 200, \"body\": \"\"}\n");
  put(prod_root + "/watch.json", "{\"symbols\": {\"ABCD\": {\"tier\": 1}}}");
  std::map<std::string, std::string> opt = {{"--from", "1796960000"}, {"--to", "1796990000"}, {"--recorded", rec},
                                            {"--sources", "nasdaq"}, {"--json", "1"}};
  auto run = [&](J &out) {
    std::ostringstream cap;
    std::streambuf *old = std::cout.rdbuf(cap.rdbuf());
    int rc = backcheck_main(prod_root, std::vector<std::string>{}, prod_root + "/watch.json", opt, nokeys, "", {"nasdaq"});
    std::cout.rdbuf(old);
    out = J::parse(cap.str(), nullptr, false);
    return rc;
  };
  J out;
  CHECK_EQ(run(out), 0);   // never tried: skipped, not a failure, and not asked
  CHECK(out.is_object() && out["sources"].size() == 1);
  if(out.is_object() && out["sources"].size() == 1) {
    CHECK_EQ(out["sources"][0].value("skipped", ""), std::string("backup only, not used in the window"));
    CHECK_EQ(out["sources"][0].value("requests", -1), 0);
  }
  // it ran in the window (the chain was on it): asked like any source (no recorded answer here: unchecked)
  SourceStatus st = load_status(prod_root, "nasdaq");
  st.source = "nasdaq";
  st.last_try = 1796970000;
  save_status(prod_root, st);
  CHECK_EQ(run(out), 1);
  if(out.is_object() && out["sources"].size() == 1) {
    CHECK_EQ(out["sources"][0].value("skipped", "x"), std::string(""));
    CHECK(out["sources"][0].value("requests", 0) > 0);
  }
}

TEST_MAIN()
