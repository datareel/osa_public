// SPDX-License-Identifier: GPL-3.0-or-later
// The news service: sources (parse, failure and recovery, 403 backoff), the store (dedupe, crash mid-write),
// staleness alerts (once per cap), the fail-safe news veto, and the replay of a recorded news day against a frozen
// expected day file. No test fetches anything: answers are scripted or recorded (cpp/tests/fixtures/news).
#include <fcntl.h>
#include <unistd.h>

#include <cmath>
#include <filesystem>
#include <fstream>
#include <set>
#include <thread>

#include "calendar.h"
#include "json_io.h"
#include "news_alert.h"
#include "news_contract.h"
#include "news_fetch_live.h"
#include "news_rating.h"
#include "rate_limit.h"
#include "news_service.h"
#include "news_store.h"
#include "news_view.h"
#include "settings.h"
#include "test_main.h"

using namespace osa;
using namespace osa::news;
namespace fs = std::filesystem;

static std::string fxdir() { return std::string(OSA_BUILD_REPO) + "/tests/fixtures/news"; }
static Ts et(int y, int m, int d, int hh, int mm) { return cal::from_et(cal::Date{y, m, d}, hh * 60 + mm); }
static Ts fri(int hh, int mm) { return et(2026, 12, 11, hh, mm); }   // a full trading day

// A fetcher that answers from a script, and counts what was asked
struct Scripted : Fetcher {
  std::vector<Response> answers;
  size_t next = 0;
  std::vector<Request> asked;
  Response get(const Request &r) override {
    asked.push_back(r);
    if(next < answers.size()) return answers[next++];
    return answers.empty() ? Response{0, "", "no script"} : answers.back();
  }
};

static std::string halts_body(const std::string &sym, const std::string &code) {
  return "<?xml version=\"1.0\" encoding=\"utf-8\"?><rss version=\"2.0\" xmlns:ndaq=\"http://www.nasdaqtrader.com/\"><channel>"   // public-endpoint: Nasdaq Trader (test)
         "<item><title>" + sym + "</title><ndaq:HaltDate>12/11/2026</ndaq:HaltDate><ndaq:HaltTime>10:01:02.123</ndaq:HaltTime>"
         "<ndaq:IssueSymbol>" + sym + "</ndaq:IssueSymbol><ndaq:IssueName>" + sym + " Inc</ndaq:IssueName><ndaq:Market>NASDAQ</ndaq:Market>"
         "<ndaq:ReasonCode>" + code + "</ndaq:ReasonCode><ndaq:ResumptionDate></ndaq:ResumptionDate><ndaq:ResumptionTradeTime></ndaq:ResumptionTradeTime>"
         "</item></channel></rss>";
}

static std::optional<Item> item(const std::string &api, const std::string &title, Ts t, std::vector<std::string> syms = {"ABCD"},
                                const std::string &url = "", Ts fetched = 0) {
  return make_item(api, title, When::at(t), syms, url, "", "Test Wire", "news", nullptr, fetched ? fetched : t);
}

// ---- items, times, ids ----

TEST(times_parse_like_old_osa) {
  // a time with no zone is US Eastern; Z / offsets / RFC 822 zones are honoured; numbers are epoch s (ms over 1e11)
  Ts t = fri(9, 35);
  CHECK_EQ(*parse_when(When::of_text("2026-12-11 09:35:00")), t);
  CHECK_EQ(*parse_when(When::of_text("2026-12-11T14:35:00Z")), t);
  CHECK_EQ(*parse_when(When::of_text("2026-12-11T09:35:00-05:00")), t);
  CHECK_EQ(*parse_when(When::of_text("Fri, 11 Dec 2026 14:35:00 GMT")), t);
  CHECK_EQ(*parse_when(When::of_text("Fri, 11 Dec 2026 09:35:00 -0500")), t);
  CHECK_EQ(*parse_when(When::of_text("Fri, 11 Dec 2026 09:35:00 EST")), t);
  CHECK_EQ(*parse_when(When::of_text("12/11/2026 09:35:00")), t);
  CHECK_EQ(*parse_when(When::of_text("Dec 11, 2026")), fri(0, 0));
  CHECK_EQ(*parse_when(When::of_number(static_cast<double>(t))), t);
  CHECK_EQ(*parse_when(When::of_number(static_cast<double>(t) * 1000)), t);
  CHECK(!parse_when(When::of_text("yesterday")));
  CHECK(!parse_when(When::of_text("2026-13-11")));
  CHECK_EQ(iso_utc(t), std::string("2026-12-11T14:35:00Z"));
  CHECK_EQ(et_day(fri(23, 30)), std::string("2026-12-11"));   // 04:30 UTC the next day is still the 11th in New York
}

TEST(make_item_cleans_like_old_osa) {
  auto i = make_item("x", "  <b>Acme</b> &amp; Co.\n\tprices $5 million public offering  ", When::at(fri(8, 0)), {" abcd ", "ABCD", "brk/b", "1BAD", "toolongsymbol"},
                     "u", "", "P", "weird_kind", nullptr, fri(8, 1));
  CHECK(i.has_value());
  CHECK_EQ(i->title, std::string("Acme & Co. prices $5 million public offering"));
  CHECK((i->symbols == std::vector<std::string>{"ABCD", "BRK.B"}));
  CHECK_EQ(i->kind, std::string("news"));
  CHECK_EQ(i->rating, std::string("down_lot"));
  CHECK_EQ(i->rating_rule, std::string("offering"));
  CHECK(!make_item("x", "", When::at(fri(8, 0)), {"ABCD"}, "", "", "", "news", nullptr, 0));          // no title
  CHECK(!make_item("x", "t", When::of_text("never"), {"ABCD"}, "", "", "", "news", nullptr, 0));      // no time
  CHECK(!make_item("x", "t", When::at(fri(8, 0)), {"123"}, "", "", "", "news", nullptr, 0));          // no symbol
  // the id: the normalized title (" - Publisher" cut, a-z0-9 words) and the US Eastern day
  CHECK_EQ(normalize_title("Acme Beats Q3 - Reuters"), std::string("acme beats q3"));
  CHECK_EQ(item_id("Acme Beats Q3 - Reuters", fri(8, 0)), item_id("ACME beats Q3!", fri(17, 0)));
  CHECK(item_id("Acme Beats Q3", fri(8, 0)) != item_id("Acme Beats Q3", fri(8, 0) + 86400));
  CHECK_EQ(sha1_hex("abc"), std::string("a9993e364706816aba3e25717850c26c9cd0d89d"));
}

// ---- sources: parse the recorded answers ----

static const Recorded *first_answer(const std::vector<Recorded> &rec, const std::string &source) {
  for(const auto &r : rec)
    if(r.source == source && r.status == 200) return &r;
  return nullptr;
}

TEST(every_live_source_parses_its_recorded_answer) {
  std::string root = osa_test::scratch("src_parse");
  fs::create_directories(root + "/news/sec");
  fs::copy_file(fxdir() + "/replay_2026-12-11/company_tickers.json", root + "/news/sec/company_tickers.json");
  CHECK_EQ(source_names().size(), static_cast<size_t>(11));
  std::vector<Recorded> rec;
  std::string why;
  CHECK(load_recorded(fxdir() + "/replay_2026-12-11", rec, &why));
  // benzinga is not in the 12/11 recording (ported 12/15): its synthetic answer, fixtures/news/benzinga/news.json
  Recorded bz;
  bz.source = "benzinga";
  bz.label = "benzinga_news";
  bz.symbols = {"ABCD", "EFGH", "IJKL"};
  bz.t = fri(10, 30);
  CHECK(read_text(fxdir() + "/benzinga/news.json", bz.body));
  // A477: massive and marketaux are not in the recording either (synthetic answers, fixtures/news/free)
  std::map<std::string, Recorded> added;
  for(const std::string n : {"massive", "marketaux"}) {
    Recorded &r = added[n];
    r.source = n;
    r.symbols = n == "massive" ? std::vector<std::string>{"ABCD"} : std::vector<std::string>{"ABCD", "EFGH"};
    r.t = fri(10, 30);
    CHECK(read_text(fxdir() + "/free/" + n + ".json", r.body));
  }
  for(const auto &name : source_names()) {
    auto src = make_source(name);
    CHECK(src != nullptr);
    src->set_data_root(root);
    const Recorded *a = name == "benzinga" ? &bz : added.count(name) ? &added[name] : first_answer(rec, name);
    CHECK(a != nullptr);
    if(!a) continue;
    auto reqs = src->requests(a->symbols.empty() ? std::vector<std::string>{"NVDA"} : a->symbols, fri(0, 0), a->t);
    CHECK(!reqs.empty());
    Request req = reqs[0];
    req.symbols = a->symbols;   // a batch answer names its own symbols; a per-symbol one gets the asked symbol
    req.since = 0;
    ParseResult p = src->parse(req, a->body, a->t);
    if(!p.ok || p.items.empty()) std::cout << name << ": " << p.error << "\n";
    CHECK(p.ok);
    CHECK(!p.items.empty());
    for(const auto &i : p.items) {
      CHECK_EQ(i.api, name);
      CHECK(!i.id.empty() && !i.title.empty() && !i.symbols.empty() && !i.rating.empty());
    }
  }
}

// 13D / 13G filings: EDGAR has filed them as "SCHEDULE 13D" / "SCHEDULE 13G" since 12/2024, and the source asked
// for and accepted only "SC 13D" / "SC 13G", so none was collected. Both names are asked for and kept now (tag 13D)
TEST(sec_schedule_13d_and_13g_are_collected) {
  std::string root = osa_test::scratch("sec_13d");
  fs::create_directories(root + "/news/sec");
  fs::copy_file(fxdir() + "/replay_2026-12-11/company_tickers.json", root + "/news/sec/company_tickers.json");
  auto src = make_source("sec");
  src->set_data_root(root);
  std::set<std::string> forms;
  for(const Request &r : src->requests({}, 0, fri(10, 0)))
    for(const auto &kv : r.params)
      if(kv.first == "type") forms.insert(kv.second);
  CHECK(forms.count("SCHEDULE 13D") == 1 && forms.count("SCHEDULE 13G") == 1 && forms.count("SC 13D") == 1);
  auto entry = [](const std::string &form, const std::string &n) {
    return "<entry><title>" + form + " - ALTQ (0009000001) (Subject)</title><link rel=\"alternate\" type=\"text/html\" "
           "href=\"https://www.sec.gov/Archives/edgar/data/9000001/" + n + "-index.htm\"/><summary type=\"html\">&lt;b&gt;Filed:"   // public-endpoint: SEC
           "&lt;/b&gt; 2026-12-11</summary><updated>2026-12-11T09:5" + n + ":00-05:00</updated><id>urn:tag:sec.gov,2008:accession-number=" + n +
           "</id></entry>";
  };
  std::string body = "<?xml version=\"1.0\" encoding=\"UTF-8\" ?><feed xmlns=\"http://www.w3.org/2005/Atom\"><title>Latest Filings</title>" +
                     entry("SCHEDULE 13D", "1") + entry("SCHEDULE 13G/A", "2") + entry("SC 13G", "3") + "</feed>";
  Request req = src->requests({}, 0, fri(10, 0))[0];
  req.since = 0;
  ParseResult p = src->parse(req, body, fri(10, 0));
  CHECK(p.ok);
  CHECK_EQ(p.items.size(), static_cast<size_t>(3));
  int tagged = 0;
  for(const auto &i : p.items) {
    CHECK(i.symbols == std::vector<std::string>{"ALTQ"});
    for(const auto &t : i.tags) tagged += t == "13D";
  }
  CHECK_EQ(tagged, 3);
}

// A254: the old OSA's Alpaca news read 2 pages of 50 (next_page_token) over 72 hours; osa_prod read one page over 24 hours.
// The next page carries the answer's token; the last page (no token) asks no more; other sources have no next page.
TEST(a254_alpaca_reads_the_next_page) {
  auto al = make_source("alpaca");
  CHECK_EQ(al->settings.pages, 2);
  CHECK_EQ(al->settings.lookback_hours, 72);
  CHECK_EQ(al->settings.poll_budget_sec, 15);
  Request r;
  r.symbols = {"ABCD"};
  r.params.push_back({"symbols", "ABCD"});
  Request next;
  CHECK(al->next_page(r, R"({"news": [], "next_page_token": "tok1"})", next));
  bool tok = false;
  for(auto &kv : next.params)
    if(kv.first == "page_token") tok = kv.second == "tok1";
  CHECK(tok);
  Request again;
  CHECK(al->next_page(next, R"({"news": [], "next_page_token": "tok2"})", again));
  int toks = 0;
  for(auto &kv : again.params)
    if(kv.first == "page_token") { toks++; CHECK_EQ(kv.second, std::string("tok2")); }
  CHECK_EQ(toks, 1);   // replaced, not added twice
  CHECK(!al->next_page(r, R"({"news": [], "next_page_token": null})", next));
  CHECK(!al->next_page(r, R"({"news": []})", next));
  CHECK(!al->next_page(r, "not json", next));
  CHECK(!make_source("finviz")->next_page(r, R"({"next_page_token": "x"})", next));
}

// A280: the "fraud / charges" rule (dumped) fired on fraud detection products (12/21: FAM MSFT, TAM IBM and FAM GOOG
// plans ended on such press releases); and a roundup's strong rating stood for every symbol it listed. Now the rule
// leaves a fraud product alone, and the rating for a symbol whose ticker is not in the matched sentence is weak
// (the old OSA's rate_for: up_little / down_little, "(about another company)", conf 0.3 at most).
TEST(a280_fraud_products_and_per_symbol_ratings) {
  auto rated = [](const std::string &title, const std::string &summary, std::vector<std::string> syms) {
    auto i = make_item("x", title, When::at(fri(8, 0)), syms, "u", summary, "p", "news", nullptr, fri(8, 0));
    CHECK(i.has_value());
    return *i;
  };
  for(const char *t : {"NowVertical Partners with Google Cloud to Launch AI-Powered Fraud and Collusion Detection",
                       "Generative AI in BFSI Market Forecast to Grow as Banks Adopt Fraud Detection Tools",
                       "Acme launches anti-fraud platform for card issuers", "Acme expands fraud prevention suite"}) {
    Item i = rated(t, "", {"ACME"});
    CHECK(i.rating != "dumped");
    if(i.rating == "dumped") std::cerr << t << "\n";
  }
  for(const char *t : {"Acme CEO indicted on fraud charges", "SEC charges Acme with accounting fraud", "Acme: fraud alleged by short seller"})
    CHECK_EQ(rated(t, "", {"ACME"}).rating, std::string("dumped"));
  // a roundup: the dumped sentence names ACME; BIGCO is listed only
  Item r = rated("ACME CEO indicted on fraud charges", "Shares of peers such as BIGCO were little changed.", {"ACME", "BIGCO"});
  CHECK_EQ(r.rating, std::string("dumped"));
  CHECK_EQ(rate_for(r, "ACME").rating, std::string("dumped"));
  SymbolRating b = rate_for(r, "BIGCO");
  CHECK_EQ(b.rating, std::string("down_little"));
  CHECK_EQ(b.rule, std::string("fraud / charges (about another company)"));
  CHECK(b.conf <= 0.3);
  CHECK(r.symbol_ratings.is_object() && r.symbol_ratings.size() == 1);
  CHECK_EQ(r.symbol_ratings["BIGCO"].get<std::string>(), std::string("down_little"));
  CHECK(to_line(r).find("\"symbol_ratings\":{\"BIGCO\":\"down_little\"}") != std::string::npos);
  // one symbol, a filing, or a weak rating: no per-symbol ratings
  CHECK(rated("ACME CEO indicted on fraud charges", "", {"ACME"}).symbol_ratings.is_null());
  CHECK(rated("Acme wins a contract", "", {"ACME", "BIGCO"}).symbol_ratings.is_null());
  // a merge that adds a symbol: its rating follows
  Item m = rated("ACME CEO indicted on fraud charges", "", {"ACME"});
  CHECK(merge(m, rated("ACME CEO indicted on fraud charges", "", {"ZZZ"})));
  CHECK(m.symbol_ratings.is_object() && m.symbol_ratings.contains("ZZZ"));
  CHECK(ticker_in("ACME", "ACME: news") && !ticker_in("ACME", "ACMES rally") && !ticker_in("F", "Fraud") && ticker_in("F", "(F)"));
}

TEST(sources_refuse_answers_that_are_not_theirs) {
  Request r;
  r.symbols = {"ABCD"};
  CHECK(!make_source("finnhub")->parse(r, "{\"error\": \"API limit reached\"}", fri(9, 0)).ok);
  CHECK(!make_source("finviz")->parse(r, "<html><body>login</body></html>", fri(9, 0)).ok);
  CHECK(!make_source("alpaca")->parse(r, "{\"message\": \"forbidden\"}", fri(9, 0)).ok);
  CHECK(!make_source("benzinga")->parse(r, "{\"error\": \"bad request\"}", fri(9, 0)).ok);
  CHECK(!make_source("benzinga")->parse(r, "<?xml version=\"1.0\"?><result/>", fri(9, 0)).ok);
  CHECK(!make_source("nasdaq_halts")->parse(r, "<html><body>Access Denied", fri(9, 0)).ok);
  CHECK(!make_source("nasdaq")->parse(r, "{\"data\": null, \"status\": {\"rCode\": 400, \"bCodeMessage\": [\"bad\"]}}", fri(9, 0)).ok);
  CHECK(!make_source("google")->parse(r, "not xml", fri(9, 0)).ok);
  // a halt: its time is US Eastern, its reason code rates it
  ParseResult h = make_source("nasdaq_halts")->parse(r, halts_body("ABCD", "H11"), fri(10, 2));
  CHECK(h.ok && h.items.size() == 1);
  CHECK_EQ(h.items[0].time, fri(10, 1) + 2);
  CHECK_EQ(h.items[0].title, std::string("ABCD trading halted (H11 regulatory concern)"));
  CHECK_EQ(h.items[0].rating, std::string("down_lot"));
  CHECK_EQ(h.items[0].kind, std::string("halt"));
}

// A477: the daily budget holds however often the job runs, and starts again the next day. The other source limits (5 a
// minute) are etc/rate_limits.json's. 12/24: Marketaux's free plan is 25 a day: the budget is 24, one request (20
// symbols) every 30 minutes from 04:00 to 15:00 US Eastern = 22 (04:00, 04:30 ... 14:30), nothing outside those hours
TEST(a477_the_daily_request_budget_holds) {
  std::string prod_root = osa_test::scratch("a477_budget"), body;
  CHECK(read_text(fxdir() + "/free/marketaux.json", body));
  Store store(prod_root);
  auto src = make_source("marketaux");
  std::vector<std::string> watch;
  for(int i = 0; i < 100; i++) watch.push_back("S" + std::string(1, static_cast<char>('A' + i / 26)) + std::string(1, static_cast<char>('A' + i % 26)));
  Scripted f;
  f.answers.assign(400, Response{200, body, ""});
  auto a_day = [&](Ts from) {
    size_t before = f.asked.size();
    for(Ts t = from; t < from + 86400; t += 60) poll_source(*src, f, store, prod_root, watch, t);
    return f.asked.size() - before;
  };
  size_t first = a_day(fri(0, 0));
  CHECK_EQ(first, static_cast<size_t>(22));   // lasts the useful hours at its own pace
  SourceStatus st = load_status(prod_root, "marketaux");
  CHECK_EQ(st.requests_today, static_cast<long>(first));
  for(const auto &q : f.asked) {
    cal::EtTime e = cal::to_et(q.since + static_cast<Ts>(src->settings.lookback_hours) * 3600);
    CHECK(e.minute >= 240 && e.minute < 900);   // asked 04:00-15:00 only
    CHECK(q.symbols.size() <= 20);
  }
  src->settings.poll_sec = src->settings.slow_poll_sec = 60;   // asked every minute: still the budget
  CHECK_EQ(a_day(fri(0, 0) + 3 * 86400), static_cast<size_t>(24));
}

static std::vector<std::string> some_syms(int n) {
  std::vector<std::string> v;
  for(int i = 0; i < n; i++) v.push_back("Q" + std::string(1, static_cast<char>('A' + i / 26)) + std::string(1, static_cast<char>('A' + i % 26)));
  return v;
}

// 12/24: Marketaux answered HTTP 402 (the free plan's 25 used) from 05:56 on and was asked again every 24 minutes, a
// failed job each time. Now the 402 spends the day: one request, one WARN (news_quota_marketaux), the job exits 0 (the
// poll is no failure), no request until 04:00 the next day, no stale / failing alerts that day; the next day it polls again
TEST(marketaux_402_is_used_up_until_the_next_day) {
  std::string prod_root = osa_test::scratch("marketaux_402"), body;
  CHECK(read_text(fxdir() + "/free/marketaux.json", body));
  Store store(prod_root);
  auto src = make_source("marketaux");
  CHECK_EQ(src->settings.max_requests_per_day, 24);
  CHECK_EQ(src->settings.quota_status, 402);
  Scripted f;
  f.answers = {Response{200, body, ""}, Response{402, R"({"error": {"code": "usage_limit_reached", "message": "limit"}})", ""},
               Response{200, body, ""}};
  std::vector<std::string> watch = some_syms(40);
  PollReport ok = poll_source(*src, f, store, prod_root, watch, fri(4, 0));
  CHECK_EQ(ok.ok, 1);
  PollReport q = poll_source(*src, f, store, prod_root, watch, fri(4, 30));
  CHECK(q.ran && q.quota);
  CHECK_EQ(q.ok, 0);
  CHECK_EQ(f.asked.size(), static_cast<size_t>(2));
  CHECK(q.error.find("HTTP 402 from marketaux_news: the plan's daily quota is used up") == 0);
  SourceStatus st = load_status(prod_root, "marketaux");
  CHECK_EQ(st.failures_in_row, 0);                     // not a failed poll
  CHECK_EQ(st.requests_today, 24L);                    // the day's budget spent
  CHECK_EQ(st.quota_day, std::string("2026-12-11"));
  CHECK_EQ(st.next_try, et(2026, 12, 12, 4, 0));       // the next day's first slot
  int sent = 0;
  for(Ts t = fri(4, 31); t < fri(23, 59); t += 60) {
    size_t n = f.asked.size();
    poll_source(*src, f, store, prod_root, watch, t);
    sent += static_cast<int>(f.asked.size() - n);
    if(t % 600 == 0) check_staleness(prod_root, {"marketaux"}, t);
  }
  CHECK_EQ(sent, 0);                                    // no retry that day
  CHECK_EQ(alerts_today(prod_root, fri(12, 0), "news_quota_marketaux"), 1);   // one WARN
  CHECK_EQ(alerts_today(prod_root, fri(12, 0), "news_stale_marketaux"), 0);
  CHECK_EQ(alerts_today(prod_root, fri(12, 0), "news_failing_marketaux"), 0);
  StaleReport sr = check_staleness(prod_root, {"marketaux"}, fri(12, 0));
  CHECK(sr.problems.count("marketaux") == 1);           // still listed in the status
  // the supplement chain sees an answer (the key works), not a down provider (osa_prod owns the feeds here, else it is held)
  atomic_write(prod_root + "/etc/feeds_owner.json", J{{"schema", "feeds_owner/1"}, {"owner", "osa"}}.dump() + "\n");
  ChainPoll cp = poll_supplement(*src, f, store, prod_root, watch, fri(12, 0));
  CHECK(cp.cycle.ok);
  // the next trading day (Monday 12/14) at 04:00: asked again, the budget fresh
  PollReport mon = poll_source(*src, f, store, prod_root, watch, et(2026, 12, 14, 4, 0));
  CHECK_EQ(mon.ok, 1);
  CHECK_EQ(load_status(prod_root, "marketaux").requests_today, 1L);
}

// 12/24: Benzinga answered 401 since 12/21; tried every 30 minutes with 9 news warnings a day. Each 401 in a row now
// doubles the rest up to 6 h (30 min, 1 h, 2 h, 4 h, 6 h, 6 h) and the staleness check tells it once a day
// (news_key_refused_benzinga), not news_stale / news_failing / news_feed_failing at every check
TEST(a_key_refused_for_days_rests_longer_and_is_told_once_a_day) {
  auto src = make_source("benzinga");
  src->settings.backoff_cap_sec = 300;   // as poll_chain sets it
  CHECK_EQ(src->settings.auth_rest_cap_sec, 6 * 3600);
  std::string prod_root = osa_test::scratch("benzinga_401_days");
  Store store(prod_root);
  Scripted f;
  f.answers = {Response{401, "{\"message\": \"unauthorized\"}", ""}};
  Ts t = et(2026, 12, 14, 0, 0);
  std::vector<int> rests;
  for(Ts now = t; now < t + 2 * 86400; now += 60) {
    size_t n = f.asked.size();
    poll_source(*src, f, store, prod_root, some_syms(100), now);
    if(f.asked.size() > n) {
      SourceStatus st = load_status(prod_root, "benzinga");
      rests.push_back(static_cast<int>(st.blocked["benzinga_news"].until - now));
    }
    if(now % 300 == 0) check_staleness(prod_root, {"benzinga"}, now);
  }
  CHECK(rests.size() >= 6);
  if(rests.size() >= 6) {
    CHECK_EQ(rests[0], 1800);
    CHECK_EQ(rests[1], 3600);
    CHECK_EQ(rests[2], 7200);
    CHECK_EQ(rests[3], 14400);
    CHECK_EQ(rests[4], 21600);
    CHECK_EQ(rests[5], 21600);
  }
  CHECK(rests.size() <= 12);   // a few tries a day, not 48
  Ts day1 = et(2026, 12, 14, 12, 0), day2 = et(2026, 12, 15, 12, 0);
  CHECK_EQ(alerts_today(prod_root, day1, "news_key_refused_benzinga"), 1);   // once a day, while it lasts
  CHECK_EQ(alerts_today(prod_root, day2, "news_key_refused_benzinga"), 1);
  for(Ts d : {day1, day2}) {
    CHECK_EQ(alerts_today(prod_root, d, "news_stale_benzinga"), 0);
    CHECK_EQ(alerts_today(prod_root, d, "news_failing_benzinga"), 0);
    CHECK_EQ(alerts_today(prod_root, d, "news_feed_failing_benzinga:benzinga_news"), 0);
  }
  CHECK(check_staleness(prod_root, {"benzinga"}, day2).problems.count("benzinga") == 1);   // still listed
}

TEST(a477_an_error_answer_of_a_new_source_is_an_error) {
  Request r = make_source("massive")->requests({"ABCD"}, 0, fri(9, 0))[0];
  CHECK(!make_source("massive")->parse(r, R"({"status": "NOT_AUTHORIZED", "message": "no plan"})", fri(9, 0)).ok);
  CHECK(!make_source("marketaux")->parse(r, R"({"error": {"code": "usage_limit_reached", "message": "limit"}})", fri(9, 0)).ok);
  CHECK(!make_source("marketaux")->parse(r, "<html>", fri(9, 0)).ok);
}

TEST(requests_carry_key_placeholders_never_keys) {
  for(const auto &name : source_names()) {
    for(const auto &r : make_source(name)->requests({"ABCD", "EFGH"}, fri(0, 0), fri(9, 0))) {
      for(const auto &p : r.params)
        if(p.second.find("{key:") != std::string::npos) CHECK(!r.key_record.empty());
      CHECK(r.url.rfind("https://", 0) == 0);
      CHECK(!r.label.empty());
    }
  }
  DisabledFetcher off;
  Response r = off.get(make_source("nasdaq_halts")->requests({}, 0, fri(9, 0))[0]);
  CHECK_EQ(r.status, 0);
  CHECK(r.error.find("disabled") != std::string::npos);
}

// ---- failure, recovery, backoff ----

TEST(source_failure_and_recovery) {
  std::string prod_root = osa_test::scratch("fail_recover");
  Store store(prod_root);
  auto src = make_source("nasdaq_halts");
  Scripted f;
  f.answers = {Response{0, "", "no answer from www.nasdaqtrader.com: timeout"}, Response{200, "<html>oops</html>", ""},
               Response{200, halts_body("ABCD", "T1"), ""}};
  Ts t = fri(10, 0);
  PollReport p1 = poll_source(*src, f, store, prod_root, {}, t);
  CHECK(p1.ran && p1.ok == 0);
  SourceStatus s = load_status(prod_root, "nasdaq_halts");
  CHECK_EQ(s.failures_in_row, 1);
  CHECK(s.last_error.find("timeout") != std::string::npos);
  CHECK_EQ(s.next_try, t + 20);   // not a 403: the poll interval (the old OSA's 20 s, A113), no tight retry
  CHECK(!poll_source(*src, f, store, prod_root, {}, t + 10).ran);   // not due yet: nothing asked
  CHECK_EQ(f.asked.size(), static_cast<size_t>(1));
  PollReport p2 = poll_source(*src, f, store, prod_root, {}, t + 60);   // a page that is not the feed: a parse failure
  CHECK(p2.ok == 0 && p2.error.find("not a feed") != std::string::npos);
  CHECK_EQ(load_status(prod_root, "nasdaq_halts").failures_in_row, 2);
  PollReport p3 = poll_source(*src, f, store, prod_root, {}, t + 120);
  CHECK(p3.ok == 1 && p3.added.new_items == 1);
  s = load_status(prod_root, "nasdaq_halts");
  CHECK_EQ(s.failures_in_row, 0);
  CHECK_EQ(s.last_success, t + 120);
  CHECK_EQ(s.last_new_at, t + 120);
  CHECK_EQ(s.polls_today, 3);
  CHECK_EQ(s.errors_today, 2);
}

TEST(http_403_backs_off_exponentially_to_the_cap) {
  std::string prod_root = osa_test::scratch("b403");
  Store store(prod_root);
  auto src = make_source("nasdaq_halts");   // base 60 s, cap 900 s
  Scripted f;
  f.answers = {Response{403, "Forbidden", ""}};
  Ts t = fri(10, 0);
  std::vector<Ts> waits;
  for(int k = 0; k < 6; k++) {
    PollReport p = poll_source(*src, f, store, prod_root, {}, t);
    CHECK(p.ran && p.failed == 1);
    SourceStatus s = load_status(prod_root, "nasdaq_halts");
    waits.push_back(s.next_try - t);
    CHECK(!poll_source(*src, f, store, prod_root, {}, s.next_try - 1).ran);   // never before the block ends
    t = s.next_try;
  }
  CHECK((waits == std::vector<Ts>{60, 120, 240, 480, 900, 900}));
  CHECK_EQ(f.asked.size(), static_cast<size_t>(6));   // one request per block, nothing in between
  CHECK_EQ(backoff_sec(1, 60, 3600), 60);
  CHECK_EQ(backoff_sec(7, 60, 3600), 3600);
  CHECK(blocking_status(429) && blocking_status(503) && blocking_status(401) && !blocking_status(404));
  // the feed answers again: the block is gone, the next poll at the normal interval
  f.answers = {Response{200, halts_body("WXYZ", "LUDP"), ""}};
  f.next = 0;
  PollReport ok = poll_source(*src, f, store, prod_root, {}, t);
  CHECK_EQ(ok.ok, 1);
  SourceStatus s = load_status(prod_root, "nasdaq_halts");
  CHECK(s.blocked.empty());
  CHECK_EQ(s.next_try, t + 20);   // the halts feed's poll_sec (A113)
  CHECK_EQ(s.failures_in_row, 0);
}

TEST(a_403_stops_the_rest_of_a_per_symbol_poll) {
  std::string prod_root = osa_test::scratch("b403sym");
  Store store(prod_root);
  auto src = make_source("finnhub");
  Scripted f;
  f.answers = {Response{200, "[]", ""}, Response{429, "", ""}};
  PollReport p = poll_source(*src, f, store, prod_root, {"AAA", "BBB", "CCC", "DDD"}, fri(10, 0));
  CHECK_EQ(f.asked.size(), static_cast<size_t>(2));   // AAA answered, BBB 429: CCC and DDD never asked
  CHECK_EQ(p.blocked, 2);
  CHECK_EQ(p.ok, 1);
  SourceStatus s = load_status(prod_root, "finnhub");
  CHECK_EQ(s.blocked["finnhub_news"].http, 429);
  CHECK_EQ(s.blocked["finnhub_news"].until, fri(10, 0) + 60);
}

TEST(a_blocked_wire_feed_does_not_stop_the_others) {
  std::string prod_root = osa_test::scratch("wires");
  Store store(prod_root);
  auto src = make_source("wires");
  Scripted f;
  std::string rss = "<rss><channel><item><title>Acme (NASDAQ: ACME) wins contract</title><link>https://example.invalid/a</link>"
                    "<pubDate>Fri, 11 Dec 2026 15:00:00 GMT</pubDate></item></channel></rss>";
  f.answers = {Response{200, rss, ""}, Response{200, "<rss><channel></channel></rss>", ""}, Response{403, "Access Denied", ""}};
  PollReport p = poll_source(*src, f, store, prod_root, {}, fri(10, 0));
  CHECK_EQ(p.ok, 2);
  CHECK_EQ(p.added.new_items, 1);
  SourceStatus s = load_status(prod_root, "wires");
  CHECK_EQ(s.blocked.count("GlobeNewswire"), static_cast<size_t>(1));
  CHECK_EQ(s.failures_in_row, 0);   // two feeds answered: the source works
  CHECK_EQ(s.blocked["GlobeNewswire"].until, fri(10, 1));   // 60 s, the base
  f.next = 0;   // 10:01: its block is over, it is asked again and answers 403 again: 120 s
  f.asked.clear();
  poll_source(*src, f, store, prod_root, {}, fri(10, 1));
  CHECK_EQ(f.asked.size(), static_cast<size_t>(3));
  CHECK_EQ(load_status(prod_root, "wires").blocked["GlobeNewswire"].until, fri(10, 3));
  f.answers = {Response{200, rss, ""}};
  f.next = 0;
  f.asked.clear();
  poll_source(*src, f, store, prod_root, {}, fri(10, 2));
  CHECK_EQ(f.asked.size(), static_cast<size_t>(2));   // GlobeNewswire rests; the other two are asked
}

// ---- the store ----

TEST(dedupe_by_headline_and_source_id) {
  std::string prod_root = osa_test::scratch("dedupe");
  Store store(prod_root);
  Ts t = fri(9, 40);
  auto a = item("finnhub", "Acme wins a big contract", t, {"ACME"}, "https://example.invalid/1");
  a->source_id = "777";
  AddStats s1 = store.add({*a, *a}, t);   // twice in one poll
  CHECK_EQ(s1.new_items, 1);
  CHECK_EQ(s1.duplicates, 1);
  AddStats s2 = store.add({*a}, t + 60);   // again in the next poll
  CHECK_EQ(s2.new_items + s2.merged, 0);
  // the same headline from a second source (a publisher suffix, other case): merged, one more line
  auto b = item("nasdaq", "ACME Wins a Big Contract - Reuters", t + 30, {"ACME", "BIGCO"}, "https://example.invalid/2");
  AddStats s3 = store.add({*b}, t + 60);
  CHECK_EQ(s3.merged, 1);
  CHECK((s3.written[0].apis == std::vector<std::string>{"finnhub", "nasdaq"}));
  CHECK((s3.written[0].symbols == std::vector<std::string>{"ACME", "BIGCO"}));
  // the source edited its headline: the same source id is the same article
  auto c = item("finnhub", "Acme wins a $2 billion contract", t + 90, {"ACME"}, "https://example.invalid/1");
  c->source_id = "777";
  AddStats s4 = store.add({*c}, t + 120);
  CHECK_EQ(s4.new_items, 0);
  CHECK_EQ(s4.sid_duplicates, 1);
  // two stories that share a URL (an index page) are two items
  auto d = item("alpaca", "Story one about Acme", t, {"ACME"}, "https://example.invalid/index");
  auto e = item("alpaca", "Story two about Bigco", t, {"BIGCO"}, "https://example.invalid/index");
  CHECK_EQ(store.add({*d, *e}, t + 120).new_items, 2);
  // a restart: a new Store rebuilds both indexes from the files, nothing is added twice
  Store again(prod_root);
  AddStats s5 = again.add({*a, *b, *c, *d, *e}, t + 180);
  CHECK_EQ(s5.new_items, 0);
  CHECK_EQ(s5.merged, 0);
  auto items = again.day_items("2026-12-11");
  CHECK_EQ(items.size(), static_cast<size_t>(3));
  // and two writers (two Stores, as two processes) never add the same item twice
  Store w1(prod_root), w2(prod_root);
  auto f1 = item("finviz", "Brand new item", t, {"NEWW"});
  CHECK_EQ(w1.add({*f1}, t + 200).new_items, 1);
  CHECK_EQ(w2.add({*f1}, t + 200).new_items, 0);
}

TEST(crash_mid_write_loses_nothing_and_is_repaired) {
  std::string prod_root = osa_test::scratch("torn");
  Store store(prod_root);
  Ts t = fri(9, 40);
  auto a = item("finnhub", "First story of the day", t, {"AAAA"});
  CHECK_EQ(store.add({*a}, t).new_items, 1);
  // a crash in the middle of the next line: half a record, no newline
  std::string path = store.day_path("2026-12-11");
  std::string half = to_line(*item("finnhub", "Second story cut short", t, {"BBBB"})).substr(0, 57);
  {
    std::ofstream o(path, std::ios::app | std::ios::binary);
    o << half;
  }
  // readers skip the torn tail: the first item is there, nothing is "bad" yet
  int bad = -1;
  CHECK_EQ(store.day_items("2026-12-11", &bad).size(), static_cast<size_t>(1));
  CHECK_EQ(bad, 0);
  // the restarted writer: closes the torn line with a newline, then appends whole lines (never glued to it)
  Store restarted(prod_root);
  auto b = item("finnhub", "Second story cut short", t, {"BBBB"});
  auto c = item("nasdaq", "Third story", t, {"CCCC"});
  AddStats s = restarted.add({*a, *b, *c}, t + 60);
  CHECK_EQ(s.new_items, 2);   // the torn record was never an item: it is written whole now
  auto items = restarted.day_items("2026-12-11", &bad);
  CHECK_EQ(items.size(), static_cast<size_t>(3));
  CHECK_EQ(bad, 1);   // the closed fragment is one bad line, skipped
  std::string text;
  read_text(path, text);
  CHECK(text.find(half + "\n") != std::string::npos);
  CHECK(text.back() == '\n');
  int jbad = 0;
  CHECK_EQ(read_jsonl(path, &jbad).size(), static_cast<size_t>(3));
  CHECK_EQ(jbad, 1);
}

TEST(old_items_are_not_stored) {
  std::string prod_root = osa_test::scratch("old");
  Store store(prod_root, 8);
  auto a = item("google", "A story from last month", fri(9, 0) - 30 * 86400, {"AAAA"});
  AddStats s = store.add({*a}, fri(9, 0));
  CHECK_EQ(s.too_old, 1);
  CHECK_EQ(s.new_items, 0);
}

// ---- staleness and alerts ----

TEST(stale_source_alert_fires_once_per_cap) {
  std::string prod_root = osa_test::scratch("stale");
  SourceStatus s;
  s.source = "nasdaq_halts";
  s.last_success = fri(9, 30);
  s.last_new_at = fri(9, 30);
  CHECK(save_status(prod_root, s));
  StaleSettings ss;
  ss.daily_cap = 2;
  int written = 0;
  for(int k = 0; k < 6; k++) written += check_staleness(prod_root, {"nasdaq_halts"}, fri(11, 0) + k * 300, ss).alerts_written;
  // two keys (the source, and news overall), each at most twice today
  CHECK_EQ(alerts_today(prod_root, fri(11, 0), "news_stale_nasdaq_halts"), 2);
  CHECK_EQ(alerts_today(prod_root, fri(11, 0), "news_stale_all"), 2);
  CHECK_EQ(written, 4);
  // the next trading day starts a new count
  CHECK(check_staleness(prod_root, {"nasdaq_halts"}, et(2026, 12, 14, 10, 0), ss).alerts_written == 2);
  for(const auto &r : read_jsonl(alerts_path(prod_root))) {
    CHECK(r.contains("time") && r.contains("key") && r.contains("level") && r.contains("text"));
    CHECK_EQ(r.size(), static_cast<size_t>(4));
  }
}

TEST(staleness_uses_the_calendar) {
  std::string prod_root = osa_test::scratch("stale_cal");
  SourceStatus s;
  s.source = "nasdaq_halts";
  s.last_success = fri(16, 0);
  s.last_new_at = fri(16, 0);
  CHECK(save_status(prod_root, s));
  // Saturday: no market hours, no stale-source alert (the source has not answered for a day, it is just closed)
  StaleReport sat = check_staleness(prod_root, {"nasdaq_halts"}, et(2026, 12, 12, 11, 0));
  CHECK(!sat.market_hours);
  CHECK_EQ(alerts_today(prod_root, et(2026, 12, 12, 11, 0), "news_stale_nasdaq_halts"), 0);
  // Christmas (a holiday) likewise
  CHECK(!check_staleness(prod_root, {"nasdaq_halts"}, et(2026, 12, 25, 11, 0)).market_hours);
  // a fresh source in market hours: not stale
  s.last_success = fri(11, 0);
  s.last_new_at = fri(10, 55);
  CHECK(save_status(prod_root, s));
  StaleReport ok = check_staleness(prod_root, {"nasdaq_halts"}, fri(11, 5));
  CHECK(ok.market_hours && !ok.stale);
  // answering but nothing new for 30 min of market hours: stale overall
  StaleReport quiet = check_staleness(prod_root, {"nasdaq_halts"}, fri(11, 26));
  CHECK(quiet.stale);
  CHECK(quiet.reason.find("no new item") != std::string::npos);
  // no source enabled (the state until the takeover): stale, with the reason
  StaleReport none = check_staleness(prod_root, {}, fri(11, 0));
  CHECK(none.stale && none.reason == "no news source is enabled");
}

// A274 (H15): one good feed hid another's failures: GlobeNewswire answered 403 25 times in a row while the source showed
// failures_in_row 0. Each feed (request label) now counts its own failures in a row; at alert_after_failures (3) it is
// told (status feeds_failing, an alert), and its next good answer clears it.
// A275 (H16): the staleness checks run 04:00-20:00 on a trading day, not in the regular session only.
TEST(a274_a275_a_failing_feed_is_told_and_news_is_checked_all_session) {
  std::string prod_root = osa_test::scratch("a274");
  Store store(prod_root);
  auto src = make_source("nasdaq_halts");
  Request good = src->requests({}, 0, fri(9, 0))[0], bad = good;
  bad.label = "feedB";
  Ts t = fri(10, 0);
  for(int k = 0; k < 4; k++) {
    apply_response(*src, good, Response{200, halts_body("ABCD", "T1"), ""}, store, prod_root, t + k * 60);
    apply_response(*src, bad, Response{403, "", ""}, store, prod_root, t + k * 60 + 1);
  }
  SourceStatus st = load_status(prod_root, "nasdaq_halts");
  CHECK_EQ(st.label_fails["feedB"], 4);
  CHECK(st.label_fails.count(good.label) == 0);
  CHECK(st.label_error["feedB"].find("HTTP 403") != std::string::npos);
  CHECK(status_json(st).contains("label_fails"));
  StaleReport r = check_staleness(prod_root, {"nasdaq_halts"}, t + 250);
  CHECK(r.problems["nasdaq_halts"].find("feedB: 4 failed in a row") != std::string::npos);
  CHECK_EQ(alerts_today(prod_root, t, "news_feed_failing_nasdaq_halts:feedB"), 1);
  J status;
  CHECK(read_json(prod_root + "/news/status.json", status));
  CHECK(status["sources"]["nasdaq_halts"]["feeds_failing"].contains("feedB"));
  // its next good answer clears it
  apply_response(*src, bad, Response{200, halts_body("EFGH", "T1"), ""}, store, prod_root, t + 400);
  st = load_status(prod_root, "nasdaq_halts");
  CHECK(st.label_fails.empty());
  CHECK(!status_json(st).contains("label_fails"));
  // A275: no answer since 04:00, at 06:00 (pre-market) and at 18:00 (after hours): stale, alerted
  std::string v3 = osa_test::scratch("a275");
  SourceStatus q;
  q.source = "nasdaq_halts";
  q.last_success = fri(4, 0);
  q.last_new_at = fri(4, 0);
  CHECK(save_status(v3, q));
  StaleReport pre = check_staleness(v3, {"nasdaq_halts"}, fri(6, 0));
  CHECK(!pre.market_hours && pre.stale);
  CHECK_EQ(alerts_today(v3, fri(6, 0), "news_stale_nasdaq_halts"), 1);
  CHECK_EQ(alerts_today(v3, fri(6, 0), "news_stale_all"), 1);
  // answering, nothing new for 45 minutes after hours: not stale (3 times the 30 minutes outside the session)
  q.last_success = fri(17, 59);
  q.last_new_at = fri(17, 15);
  CHECK(save_status(v3, q));
  CHECK(!check_staleness(v3, {"nasdaq_halts"}, fri(18, 0)).stale);
  CHECK(check_staleness(v3, {"nasdaq_halts"}, fri(18, 46)).stale);
  // 20:30 and Saturday: closed, nothing told
  CHECK(!check_staleness(v3, {"nasdaq_halts"}, fri(20, 30)).market_hours);
  CHECK_EQ(alerts_today(v3, et(2026, 12, 12, 11, 0), "news_stale_nasdaq_halts"), 0);
}

// ---- the fail-safe veto ----

static TradeSettings veto_on(NewsStalePolicy p) {
  TradeSettings t;
  t.news_veto = true;
  t.news_stale_policy = p;
  return t;
}

TEST(news_view_vetoes_dilution_and_fails_safe_when_stale) {
  std::string prod_root = osa_test::scratch("view");
  Store store(prod_root);
  Ts now = fri(10, 0);
  auto off = make_item("wires", "Acme Announces Pricing of $10 Million Registered Direct Offering", When::at(now - 3600), {"ACME"}, "u1", "",
                       "PR Newswire", "press_release", nullptr, now);
  auto s3 = make_item("sec", "S-3 Bigco Inc.", When::at(now - 7200), {"BIGC"}, "u2", "", "SEC EDGAR", "filing", nullptr, now,
                      OJ{{"form", "S-3"}, {"role", "Filer"}});
  auto good = item("finnhub", "Cleanco beats estimates", now - 600, {"CLEN"});
  CHECK(off && s3 && good);
  store.add({*off, *s3, *good}, now);
  // the service is healthy (a source answered and brought news a minute ago)
  SourceStatus st;
  st.source = "finnhub";
  st.last_success = now - 60;
  st.last_new_at = now - 60;
  save_status(prod_root, st);
  check_staleness(prod_root, {"finnhub"}, now);
  NewsView v(prod_root);
  v.refresh(now);
  CHECK(!v.stale());
  NewsVerdict a = v.check("ACME", now, 24);
  CHECK(a.veto && !a.stale);
  CHECK(a.reason.find("offering") != std::string::npos);
  CHECK(v.check("BIGC", now, 24).veto);   // an S-3 shelf
  NewsVerdict c = v.check("CLEN", now, 24);
  CHECK(!c.veto && !c.stale && c.reason.empty());
  CHECK(v.check("ACME", now, 1).veto);   // 60 min old: inside a 1 h window
  CHECK(!v.check("BIGC", now, 1).veto);   // 2 h old: outside a 1 h window
  // the gate: veto on refuses ACME with the reason, passes CLEN with no reason; veto off says nothing
  CHECK(news_gate(veto_on(NewsStalePolicy::Block), a).refuse);
  NewsGate gc = news_gate(veto_on(NewsStalePolicy::Block), c);
  CHECK(!gc.refuse && gc.reason.empty());
  TradeSettings offs;
  CHECK(!news_gate(offs, a).refuse && news_gate(offs, a).reason.empty());
  // the news check stops: 20 min later its status is too old, and the view says stale (never a silent pass)
  v.refresh(now + 20 * 60);
  CHECK(v.stale());
  NewsVerdict sc = v.check("CLEN", now + 20 * 60, 24);
  CHECK(sc.stale && !sc.veto);
  CHECK(sc.reason.find("min old") != std::string::npos);
  NewsGate blocked = news_gate(veto_on(NewsStalePolicy::Block), sc);
  CHECK(blocked.refuse);
  CHECK(blocked.reason.find("news stale, entry blocked") != std::string::npos);
  NewsGate allowed = news_gate(veto_on(NewsStalePolicy::Allow), sc);
  CHECK(!allowed.refuse);
  CHECK(allowed.reason.find("news stale, entry allowed") != std::string::npos);
  // a stale view still vetoes what it knows
  CHECK(news_gate(veto_on(NewsStalePolicy::Allow), v.check("ACME", now + 20 * 60, 24)).refuse);
  // no status file at all: stale
  NewsView empty(osa_test::scratch("view_none"));
  empty.refresh(now);
  CHECK(empty.check("CLEN", now, 24).stale);
}

TEST(news_settings_are_typed_and_the_policy_is_required) {
  J j = {{"name", "t1"}, {"run_mode", "virtual"}, {"model", "sip_rules"}, {"settings", {{"news_veto", true}}}};
  CoreConfig c;
  std::vector<std::string> e;
  CHECK(!load_core_config(j, c, e));
  bool said = false;
  for(auto &x : e) said = said || x.find("news_stale_policy (block|allow) is required") != std::string::npos;
  CHECK(said);
  j["settings"]["news_stale_policy"] = "block";
  CHECK(load_core_config(j, c, e));
  CHECK(c.trade.news_veto && c.trade.news_stale_policy == NewsStalePolicy::Block);
  j["settings"]["news_stale_policy"] = "maybe";
  CHECK(!load_core_config(j, c, e));
  j["settings"]["news_stale_policy"] = "allow";
  j["settings"]["news_veto_hours"] = 0;
  CHECK(!load_core_config(j, c, e));
}

// ---- jobs: every news source ships disabled ----

TEST(every_news_source_job_is_disabled) {
  std::string jobs = std::string(OSA_BUILD_REPO) + "/etc/jobs.json";
  CHECK(enabled_sources(jobs).empty());
  J j;
  CHECK(read_json(jobs, j));
  int found = 0;
  for(const auto &job : j["jobs"]) {
    std::string n = job.value("name", "");
    if(n.rfind("news_source_", 0) != 0) continue;
    CHECK(!job.value("enabled", true));
    if(n == "news_source_email") continue;   // the mailbox source: not an HTTP source (test_news_email)
    found++;
    CHECK(make_source(n.substr(12)) != nullptr);
  }
  // the company news sources are one chain with one job (docs/data_providers.md); the supplements keep theirs
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  const data::ChainConfig &news = pc.services["news"];
  CHECK_EQ(found, static_cast<int>(news.supplements.size()));
  CHECK(!job_enabled(jobs, "news_chain"));
  bool chain_job = false;
  for(const auto &job : j["jobs"]) chain_job = chain_job || job.value("name", "") == "news_chain";
  CHECK(chain_job);
  CHECK_EQ(news.chain.size() + news.supplements.size(), source_names().size());
  for(const auto &p : news.chain) CHECK(make_source(p.name) != nullptr);
  // benzinga (paid, ported 12/15) is a chain source: polled by the one disabled news_chain job, never by a job of its
  // own (`poll --source benzinga` is refused for a chain source)
  CHECK(news.find("benzinga") != nullptr && news.find("benzinga")->paid);
  bool own = false;
  for(const auto &job : j["jobs"]) own = own || job.value("name", "") == "news_source_benzinga";
  CHECK(!own);
  // nasdaq (free, 12/15) is the chain's backup only: no job of its own either
  CHECK(news.find("nasdaq") != nullptr && !news.find("nasdaq")->paid);
  for(const auto &job : j["jobs"]) CHECK(job.value("name", "") != "news_source_nasdaq");
}

TEST(news_chain_order_is_old_osas_paid_sources) {
  // the old OSA's news_apis registry: finviz, benzinga, alpaca (all paid), then nasdaq, the free backup asked only when
  // all three fail or rest (the owner 12/15); the other free company news sources are supplements (D46)
  data::ProvidersConfig pc;
  std::vector<std::string> errs;
  CHECK(data::load_providers_file(std::string(OSA_BUILD_REPO) + "/etc/providers.json", pc, errs));
  const data::ChainConfig &news = pc.services["news"];
  std::vector<std::string> got;
  for(const auto &p : news.chain) {
    got.push_back(p.name);
    CHECK_EQ(p.paid, p.name != "nasdaq");
  }
  CHECK((got == std::vector<std::string>{"finviz", "benzinga", "alpaca", "nasdaq"}));
  CHECK(std::find(news.supplements.begin(), news.supplements.end(), "nasdaq") == news.supplements.end());
  CHECK(news.poll_all());   // every cycle, all three (the owner 12/15)
  CHECK(std::find(news.supplements.begin(), news.supplements.end(), "benzinga") == news.supplements.end());
  // the poll order of the sources follows it
  const auto &n = source_names();
  auto at = [&](const char *s) { return std::find(n.begin(), n.end(), s) - n.begin(); };
  CHECK(at("finviz") < at("benzinga") && at("benzinga") < at("alpaca") && at("alpaca") < at("finnhub"));
}

// ---- benzinga (the old OSA news_apis.cpp Benzinga, ported 12/15) ----

static std::string joined(const std::vector<std::string> &v) {
  std::string o;
  for(size_t i = 0; i < v.size(); i++) o += (i ? "," : "") + v[i];
  return o;
}
static std::vector<std::string> syms(int n) {
  std::vector<std::string> v;
  for(int i = 0; i < n; i++) v.push_back("S" + std::to_string(1000 + i));
  return v;
}

TEST(benzinga_requests_match_old_osa) {
  auto src = make_source("benzinga");
  CHECK(src != nullptr);
  CHECK(src->kind() == SourceKind::Batch);
  // the old OSA's defaults: poll 60 s, 500 symbols, batches of 50; its 30 requests a minute is the shared limiter's
  // entry (etc/rate_limits.json "benzinga"), not a per-source pacing
  CHECK_EQ(src->settings.poll_sec, 60);
  CHECK_EQ(src->settings.max_symbols, 500);
  CHECK_EQ(src->settings.batch_size, 50);
  CHECK_EQ(src->settings.rate_per_min, 0);
  CHECK_EQ(src->settings.lookback_hours, 72);
  // 500 symbols: 10 requests of 50 (the old OSA's log: "benzinga: 500 symbols, 10 requests")
  std::vector<std::string> w = syms(500);
  auto reqs = src->requests(w, fri(0, 0) - 72 * 3600, fri(9, 0));
  CHECK_EQ(reqs.size(), static_cast<size_t>(10));
  for(size_t i = 0; i < reqs.size(); i++) {
    const Request &r = reqs[i];
    CHECK_EQ(r.url, std::string("https://api.benzinga.com/api/v2/news"));   // public-endpoint: Benzinga (test, never fetched)
    CHECK_EQ(r.label, std::string("benzinga_news"));
    CHECK_EQ(r.key_record, std::string("news/benzinga"));
    CHECK_EQ(r.symbols.size(), static_cast<size_t>(50));
    CHECK_EQ(r.symbols.front(), w[i * 50]);
    // the old OSA's params, in its order; the key only as a placeholder
    Params want = {{"token", "{key:token}"}, {"tickers", joined(r.symbols)}, {"pageSize", "100"},
                   {"displayOutput", "abstract"}, {"dateFrom", "2026-12-08"}};
    CHECK(r.params == want);
    CHECK((r.headers == Params{{"Accept", "application/json"}}));   // the old OSA's get_json header
  }
  // a short list: one partial batch; the URL text keeps the placeholder
  auto one = src->requests(syms(70), fri(9, 0), fri(9, 0));
  CHECK_EQ(one.size(), static_cast<size_t>(2));
  CHECK_EQ(one[1].symbols.size(), static_cast<size_t>(20));
  CHECK_EQ(full_url(one[0]).find("token={key:token}&tickers=S1000%2CS1001"), std::string("https://api.benzinga.com/api/v2/news?").size());   // public-endpoint: Benzinga (test, never fetched)
}

TEST(benzinga_parses_a_canned_answer_like_old_osa) {
  std::string body;
  CHECK(read_text(fxdir() + "/benzinga/news.json", body));
  auto src = make_source("benzinga");
  Request req = src->requests({"ABCD", "EFGH", "IJKL"}, fri(0, 0), fri(10, 30))[0];
  ParseResult p = src->parse(req, body, fri(10, 30));
  CHECK(p.ok);
  // 5 stories: one names only a symbol outside the batch, one has no time; both dropped
  CHECK_EQ(p.items.size(), static_cast<size_t>(3));
  if(p.items.size() != 3) return;
  const Item &a = p.items[0], &b = p.items[1], &c = p.items[2];
  CHECK_EQ(a.api, std::string("benzinga"));
  CHECK_EQ(a.publisher, std::string("Benzinga"));
  CHECK((a.symbols == std::vector<std::string>{"ABCD"}));
  CHECK_EQ(a.time, fri(9, 35));
  CHECK_EQ(a.kind, std::string("news"));
  CHECK_EQ(a.url, std::string("https://www.example.com/news/abcd-sales"));   // public-endpoint: none (an example.com test URL, never fetched)
  CHECK_EQ(a.summary, std::string("ABCD said quarterly sales came in above forecasts."));
  CHECK_EQ(a.source_id, std::string("61000001"));
  CHECK((b.symbols == std::vector<std::string>{"EFGH"}));   // ZZZZ was not asked about
  CHECK_EQ(b.kind, std::string("analyst"));                 // the "Analyst Ratings" channel
  CHECK_EQ(c.kind, std::string("press_release"));
  CHECK_EQ(c.rating, std::string("down_lot"));               // an offering
  // the object shapes the old OSA reads: {"data": [...]} and {"news": [...]}; an empty answer is no items, not an error
  OJ arr = OJ::parse(body);
  CHECK_EQ(src->parse(req, OJ{{"data", arr}}.dump(), fri(10, 30)).items.size(), static_cast<size_t>(3));
  CHECK_EQ(src->parse(req, OJ{{"news", arr}}.dump(), fri(10, 30)).items.size(), static_cast<size_t>(3));
  ParseResult empty = src->parse(req, "[]", fri(10, 30));
  CHECK(empty.ok && empty.items.empty());
  // stocks as plain strings (the old OSA accepts both)
  ParseResult plain = src->parse(req, R"([{"id": 9, "created": "2026-12-11T15:00:00Z", "title": "IJKL news", "stocks": ["IJKL"]}])", fri(10, 30));
  CHECK(plain.ok && plain.items.size() == 1 && plain.items[0].symbols == std::vector<std::string>{"IJKL"});
}

namespace {
const char *const FAKE_BZ_KEY = "FAKEbzKEY-not-real-0123456789";
struct FakeKeys : KeyReader {
  bool field(const std::string &record, const std::string &f, std::string &out) override {
    if(record != "news/benzinga" || f != "token") return false;
    out = FAKE_BZ_KEY;
    return true;
  }
};
// the live fetcher with a stub HTTP send: answers with the URL it was asked (a provider that echoes the request),
// and a pacing clock that never sleeps
struct StubHttp : CurlFetcher {
  explicit StubHttp(KeyReader &k) : CurlFetcher(k) {}
  int status = 401;
  std::vector<std::string> sent;
  double clock = 1000;
  std::vector<double> waits;
  Response send(const Request &, const std::string &url, const std::vector<std::string> &) override {
    sent.push_back(url);
    return Response{status, "{\"message\": \"invalid token: " + url + "\"}", status ? "" : "transport failed for " + url};
  }
  double mono_now() override { return clock; }
  void wait_sec(double s) override {
    waits.push_back(s);
    clock += s;
  }
};
}  // namespace

// Yahoo's cookie jar ($OSA_PROD_DATA/var/yahoo/cookies.txt): its folder is made on use, owner only (feed test 12/15:
// the folder did not exist, curl never kept the cookie and every crumb failed)
TEST(cookie_jar_folder_is_made_on_use) {
  std::string prod_root = osa_test::scratch("cookie_jar");
  std::filesystem::remove_all(prod_root + "/var");
  FakeKeys keys;
  StubHttp f(keys);
  f.set_cookie_file(prod_root + "/var/yahoo/cookies.txt");
  CHECK(std::filesystem::is_directory(prod_root + "/var/yahoo"));
  auto p = std::filesystem::status(prod_root + "/var/yahoo").permissions();
  CHECK((p & (std::filesystem::perms::group_all | std::filesystem::perms::others_all)) == std::filesystem::perms::none);
  f.set_cookie_file(prod_root + "/var/yahoo/cookies.txt");   // already there: nothing changes, no error
  CHECK(std::filesystem::is_directory(prod_root + "/var/yahoo"));
  f.set_cookie_file("");                               // no jar: nothing made
}

// Security S2 (12/19): a key carried in a header (Alpaca's APCA-API-* headers) turns redirects off for that request   (guard-ok: header names, no key)
// (libcurl re-sends custom headers to a redirect's host); a key in the query alone, or none, keeps them
struct SeenHeaderKey : StubHttp {
  explicit SeenHeaderKey(KeyReader &k) : StubHttp(k) {}
  std::vector<bool> seen;
  Response send(const Request &r, const std::string &url, const std::vector<std::string> &h) override {
    seen.push_back(key_in_header());
    return StubHttp::send(r, url, h);
  }
};
TEST(a_key_in_a_header_follows_no_redirect) {
  FakeKeys keys;
  SeenHeaderKey f(keys);
  Request q;
  q.source = "benzinga";
  q.url = "https://example.invalid/news";
  q.key_record = "news/benzinga";
  q.params = {{"token", "{key:token}"}};
  f.get(q);                                   // key in the query
  Request h = q;
  h.params.clear();
  h.headers = {{"X-Key", "{key:token}"}};
  f.get(h);                                   // key in a header
  Request n = q;
  n.params = {{"q", "AAPL"}};
  n.key_record.clear();
  f.get(n);                                   // no key
  CHECK_EQ(f.seen.size(), size_t(3));
  CHECK(!f.seen[0]);
  CHECK(f.seen[1]);
  CHECK(!f.seen[2]);
}

TEST(benzinga_error_path_never_carries_the_key) {
  std::string prod_root = osa_test::scratch("bz_key");
  FakeKeys keys;
  auto src = make_source("benzinga");
  for(int status : {401, 200, 0}) {
    StubHttp f(keys);
    f.status = status;
    Store store(prod_root);
    SourceStatus clear;
    clear.source = "benzinga";
    save_status(prod_root, clear);
    PollReport r = poll_source(*src, f, store, prod_root, {"ABCD", "EFGH"}, fri(9, 0));
    CHECK(r.ran);
    CHECK_EQ(r.ok, 0);
    CHECK(!f.sent.empty() && f.sent[0].find(FAKE_BZ_KEY) != std::string::npos);   // the stub did get the key
    CHECK(!r.error.empty());
    CHECK(r.error.find(FAKE_BZ_KEY) == std::string::npos);
    std::string st;
    CHECK(read_text(status_path(prod_root, "benzinga"), st));
    CHECK(st.find(FAKE_BZ_KEY) == std::string::npos);
    CHECK(st.find("FAKEbz") == std::string::npos);
    if(status == 200) CHECK(r.error.find("benzinga: invalid token") == 0);   // the message is kept, the key is not
  }
  // the answer itself: the fetcher removes the filled key before a source sees it
  StubHttp f(keys);
  f.status = 200;
  Response resp = f.get(src->requests({"ABCD"}, fri(0, 0), fri(9, 0))[0]);
  CHECK(resp.body.find(FAKE_BZ_KEY) == std::string::npos);
  CHECK(resp.body.find("[key]") != std::string::npos);
  // and a token= value in a provider's own message is cut out
  Request req;
  ParseResult p = src->parse(req, "{\"error\": \"bad url ?token=abcdef0123456789&tickers=X\"}", fri(9, 0));
  CHECK(!p.ok && p.error.find("abcdef0123456789") == std::string::npos);
}

TEST(paid_news_sources_are_paced_like_old_osa) {
  // the shared limits (etc/rate_limits.json): benzinga 30 a minute (its own entry), finviz 30, finnhub 50
  data::RateLimits lim;
  std::vector<std::string> errs;
  CHECK(data::load_rate_limits_file(std::string(OSA_BUILD_REPO) + "/etc/rate_limits.json", lim, errs));
  for(auto [name, per_min] : std::vector<std::pair<std::string, double>>{{"benzinga", 30}, {"finviz", 30}, {"finnhub", 50}}) {
    const data::HostLimit *h = lim.find(name);
    CHECK(h != nullptr);
    if(h) CHECK(std::fabs(h->min_interval_sec - 60.0 / per_min) < 1e-9);
  }
  CHECK(lim.find("alpaca") == nullptr);   // Alpaca's domain also carries the market data: its news is paced per source
  // benzinga through the gate: the 10 requests of a 500 symbol poll are 2 s apart (18 s of waits), fake clock
  std::string prod_root = osa_test::scratch("bz_pace");
  FakeKeys keys;
  StubHttp f(keys);
  f.status = 200;
  double clock = 1000, slept = 0;
  data::RateGate gate(f, lim, prod_root + "/var/rate_limits", 0, [&] { return clock; }, [&](double s) { slept += s; clock += s; });
  auto src = make_source("benzinga");
  src->settings.poll_budget_sec = 0;   // the pacing only: the budget (A247) runs on the real clock, and a slow disk cut this poll
  Store store(prod_root);
  PollReport r = poll_source(*src, gate, store, prod_root, syms(500), fri(9, 0));
  CHECK_EQ(r.requests, 10);
  CHECK_EQ(f.sent.size(), static_cast<size_t>(10));
  CHECK(slept > 17.99 && slept < 18.01);
  CHECK(f.waits.empty() || f.waits.back() == 0);   // no second, per-source pacing on top
  // alpaca news: the old OSA's 60 a minute, per label, through the gate to the live fetcher (17 requests: 16 s of waits)
  auto al = make_source("alpaca");
  al->settings.poll_budget_sec = 0;
  CHECK_EQ(al->settings.rate_per_min, 60);
  StubHttp g(keys);
  data::RateGate gate2(g, lim, prod_root + "/var/rate_limits", 0, [&] { return clock; }, [&](double s) { clock += s; });
  Store store2(prod_root);
  poll_source(*al, gate2, store2, prod_root, syms(500), fri(9, 0));
  double total = 0;
  for(double w : g.waits) total += w;
  CHECK_EQ(g.waits.size(), static_cast<size_t>(17));
  CHECK(total > 15.99 && total < 16.01);
  CHECK_EQ(make_source("finviz")->settings.rate_per_min, 0);   // finviz: the shared limiter only
}

// ---- the replay of a recorded news day ----

TEST(replay_of_a_recorded_day_matches_the_frozen_day_file) {
  // cpp/tests/fixtures/news/replay_2026-12-11: answers rebuilt from the old OSA's stored items of 12/11 (6 per source,
  // ~/osa_prod_data/tools/news_reconstruct.py) plus two halts 403s; each answer is applied at its recorded time.
  // expected/<day>.jsonl is the frozen osa_prod output (reviewed 12/14: every id equals the old OSA's id of the same item).
  std::string dir = fxdir() + "/replay_2026-12-11";
  std::string prod_root = osa_test::scratch("replay");
  fs::create_directories(prod_root + "/news/sec");
  fs::copy_file(dir + "/company_tickers.json", prod_root + "/news/sec/company_tickers.json");
  std::vector<Recorded> rec;
  std::string why;
  CHECK(load_recorded(dir, rec, &why));
  ReplaySummary s = replay(rec, prod_root, source_names(), 300);
  CHECK_EQ(s.responses, static_cast<int>(rec.size()));
  CHECK_EQ(s.failures, 2);   // the two 403s
  int days = 0;
  for(const auto &e : fs::directory_iterator(dir + "/expected")) {
    std::string want, got;
    read_text(e.path().string(), want);
    read_text(prod_root + "/news/items/" + e.path().filename().string(), got);
    if(want != got) std::cout << "replay differs: " << e.path().filename().string() << "\n";
    CHECK(want == got);
    days++;
  }
  CHECK(days >= 1);
  // the halts source recovered after its 403s, and its status says so
  SourceStatus h = load_status(prod_root, "nasdaq_halts");
  CHECK_EQ(h.failures_in_row, 0);
  CHECK(h.blocked.empty());
  // the same replay again into the same root adds nothing (dedupe)
  ReplaySummary again = replay(rec, prod_root, {}, 0);
  CHECK_EQ(again.new_items, 0);
}

// ---- nasdaq: the news chain's free backup (the owner 12/15) ----

namespace {
// answers every request with an empty Nasdaq page after sleeping `sleep_s`; records what it was asked
struct SleepyNasdaq : Fetcher {
  double sleep_s = 0;
  std::vector<Request> asked;
  Response get(const Request &r) override {
    asked.push_back(r);
    if(sleep_s > 0) std::this_thread::sleep_for(std::chrono::duration<double>(sleep_s));
    return Response{200, "{\"data\": {\"rows\": []}, \"status\": {\"rCode\": 200}}", ""};
  }
};
}  // namespace

TEST(nasdaq_backup_asks_the_top_20_watched_with_a_10_s_timeout) {
  auto src = make_source("nasdaq");
  CHECK_EQ(src->settings.max_symbols, 20);
  CHECK(!src->settings.rotate_symbols);
  CHECK_EQ(src->settings.request_timeout_sec, 10);
  CHECK_EQ(src->settings.poll_deadline_sec, 60);
  std::string prod_root = osa_test::scratch("nasdaq_top20");
  Store store(prod_root);
  SleepyNasdaq f;
  std::vector<std::string> watch = syms(50);
  PollReport r = poll_source(*src, f, store, prod_root, watch, fri(9, 0));
  CHECK_EQ(r.requests, 20);
  CHECK_EQ(f.asked.size(), static_cast<size_t>(20));
  for(size_t k = 0; k < f.asked.size(); k++) {
    CHECK((f.asked[k].symbols == std::vector<std::string>{watch[k]}));   // the top of the watch list, in its order
    CHECK_EQ(f.asked[k].timeout_sec, 10);
  }
  // the next poll: the same top 20 again (no rotation through the list)
  f.asked.clear();
  poll_source(*src, f, store, prod_root, watch, fri(9, 0) + src->settings.poll_sec);
  CHECK_EQ(f.asked.size(), static_cast<size_t>(20));
  if(!f.asked.empty()) CHECK((f.asked.front().symbols == std::vector<std::string>{watch[0]}));
}

TEST(nasdaq_poll_deadline_cuts_a_source_that_hangs) {
  // a stub that sleeps 0.4 s a request, the deadline 1 s: the poll stops after about 3 of 20 requests, not 8 s later
  auto src = make_source("nasdaq");
  src->settings.poll_deadline_sec = 1;
  std::string prod_root = osa_test::scratch("nasdaq_deadline");
  Store store(prod_root);
  SleepyNasdaq f;
  f.sleep_s = 0.4;
  auto t0 = std::chrono::steady_clock::now();
  PollReport r = poll_source(*src, f, store, prod_root, syms(50), fri(9, 0));
  double took = std::chrono::duration<double>(std::chrono::steady_clock::now() - t0).count();
  CHECK(f.asked.size() >= 2 && f.asked.size() <= 5);
  CHECK(took < 4);
  CHECK(r.error.find("poll deadline 1 s reached after") == 0);
  CHECK(r.ok > 0);   // what answered before the cut is kept
}

// ---- A247: a time budget per poll, a refused key rests 30 min ----

namespace {
// answers a fixed body, and keeps a fake clock: each request takes per_req seconds (pacing and answer)
struct Clocked : Fetcher {
  Response answer;
  double t = 1000, per_req = 2;
  std::vector<Request> asked;
  Response get(const Request &r) override {
    asked.push_back(r);
    t += per_req;
    return answer;
  }
  double clock_sec() const override { return t; }
};

Response finviz_answer() {
  std::vector<Recorded> rec;
  std::string why;
  load_recorded(fxdir() + "/replay_2026-12-11", rec, &why);
  for(const auto &r : rec)
    if(r.source == "finviz" && r.status == 200) return Response{200, r.body, ""};
  return Response{0, "", "no finviz recording"};
}
}  // namespace

TEST(paid_chain_sources_have_a_budget_that_fits_the_one_minute_slot) {
  int total = 0;
  for(const char *n : {"finviz", "benzinga", "alpaca"}) {
    auto src = make_source(n);
    CHECK(src->settings.poll_budget_sec > 0);
    CHECK_EQ(src->settings.request_timeout_sec, 15);
    CHECK_EQ(src->settings.auth_rest_sec, 1800);
    total += src->settings.poll_budget_sec;
  }
  CHECK(total <= 50);   // the news_chain job runs every minute: a run ends well inside its slot
}

TEST(finviz_poll_stops_at_its_budget_and_the_next_poll_goes_on_from_there) {
  // 2 s a request (finviz's 30 a minute) and the 25 s budget (A254): 12 of the 40 requests, a planned stop, not an error.
  // The budget fix: the 12th starts with 3 s left, so its timeout is 3 s, not 15; with 1 s left the 13th is not sent
  auto src = make_source("finviz");
  std::string prod_root = osa_test::scratch("finviz_budget");
  Store store(prod_root);
  Clocked f;
  f.answer = finviz_answer();
  CHECK_EQ(f.answer.status, 200);
  std::vector<std::string> watch = syms(614);
  PollReport r = poll_source(*src, f, store, prod_root, watch, fri(10, 0));
  CHECK_EQ(f.asked.size(), static_cast<size_t>(12));
  CHECK_EQ(r.requests, 12);
  CHECK_EQ(r.ok, 12);
  CHECK(r.error.empty());
  CHECK_EQ(r.cut, std::string("budget 25 s: asked 12 of 40 requests"));
  CHECK(r.secs >= 23.9 && r.secs <= 24.1);
  CHECK((f.asked.front().symbols.front() == watch[0]));
  CHECK((f.asked.back().symbols.back() == watch[119]));
  CHECK(f.asked.front().timeout_sec == 15);
  CHECK_EQ(f.asked.back().timeout_sec, 3);   // the time left, not 15
  // the next poll: from the first symbol not asked (120), not from 400
  f.asked.clear();
  poll_source(*src, f, store, prod_root, watch, fri(10, 0) + src->settings.poll_sec);
  CHECK_EQ(f.asked.size(), static_cast<size_t>(12));
  if(!f.asked.empty()) CHECK((f.asked.front().symbols.front() == watch[120]));
  // a fast answer: no cut, all 40 asked
  f.asked.clear();
  f.per_req = 0.1;
  PollReport fast = poll_source(*src, f, store, prod_root, watch, fri(10, 0) + 2 * src->settings.poll_sec);
  CHECK_EQ(f.asked.size(), static_cast<size_t>(40));
  CHECK(fast.cut.empty());
}

TEST(a_refused_key_rests_30_minutes_one_try_each_rest) {
  // benzinga answers 401 (the key refused): one request, then the label rests 1800 s; the chain's 300 s probe cap does
  // not shorten it, so the polls in between send nothing
  auto src = make_source("benzinga");
  src->settings.backoff_cap_sec = 300;   // as poll_chain sets it from the chain's probe_cap_sec
  std::string prod_root = osa_test::scratch("benzinga_auth_rest");
  Store store(prod_root);
  Clocked f;
  f.answer = Response{401, "{\"message\": \"unauthorized\"}", ""};
  Ts t0 = fri(10, 0);
  PollReport r = poll_source(*src, f, store, prod_root, syms(500), t0);
  CHECK_EQ(f.asked.size(), static_cast<size_t>(1));   // the other 9 requests share the label: not sent
  CHECK_EQ(r.error, std::string("HTTP 401 from benzinga_news: key refused, resting 1800 s"));
  int sent_in_rest = 0;
  for(int m = 1; m < 30; m++) {
    f.asked.clear();
    PollReport q = poll_source(*src, f, store, prod_root, syms(500), t0 + m * 60);
    sent_in_rest += static_cast<int>(f.asked.size());
    CHECK(!q.ran);
  }
  CHECK_EQ(sent_in_rest, 0);
  f.asked.clear();
  poll_source(*src, f, store, prod_root, syms(500), t0 + 1800);   // the rest over: one try
  CHECK_EQ(f.asked.size(), static_cast<size_t>(1));
  // a 429 keeps the short backoff
  auto fz = make_source("finviz");
  std::string v3 = osa_test::scratch("finviz_429_backoff");
  Store s3(v3);
  f.asked.clear();
  f.answer = Response{429, "", ""};
  PollReport r3 = poll_source(*fz, f, s3, v3, syms(50), t0);
  CHECK(r3.error.find(": blocked 60 s") != std::string::npos);
}

// ---- A248: the e-mail reader has a status file, is in `news status` / the staleness check / the GUI ----

TEST(email_reader_writes_its_status_and_is_watched) {
  std::string prod_root = osa_test::scratch("email_status");
  Ts t = fri(10, 0);
  record_email_status(prod_root, true, "", 7, 2, t);
  SourceStatus st = load_status(prod_root, "email");
  CHECK_EQ(st.last_success, t);
  CHECK_EQ(st.failures_in_row, 0);
  CHECK_EQ(st.last_new_at, t);
  CHECK_EQ(st.new_today, 2L);
  CHECK_EQ(st.items_today, 7L);
  CHECK(fs::exists(prod_root + "/news/status/email.json"));   // the GUI's Sources page lists news/status/*.json
  // three failed logins in a row: failing, last error kept, last success unchanged
  for(int k = 1; k <= 3; k++) record_email_status(prod_root, false, "mailbox: login refused", 0, 0, t + k * 120);
  st = load_status(prod_root, "email");
  CHECK_EQ(st.failures_in_row, 3);
  CHECK_EQ(st.last_error, std::string("mailbox: login refused"));
  CHECK_EQ(st.last_success, t);
  // the job news_source_email enabled: watched; the staleness check names it and alerts
  std::string jobs = prod_root + "/jobs.json";
  CHECK(atomic_write(jobs, R"({"jobs":[{"name":"news_source_email","enabled":true}]})"));
  data::ChainConfig none;
  auto w = watched_sources(jobs, none, prod_root);
  CHECK(std::find(w.begin(), w.end(), "email") != w.end());
  StaleReport r = check_staleness(prod_root, w, t + 3600, StaleSettings());
  CHECK(r.problems.count("email") == 1);
  CHECK(r.problems["email"].find("3 failed polls in a row: mailbox: login refused") != std::string::npos);
  CHECK(alerts_today(prod_root, t, "news_stale_email") == 1);
  CHECK(alerts_today(prod_root, t, "news_failing_email") == 1);
  // read again: ok, the failure count cleared
  record_email_status(prod_root, true, "", 0, 0, t + 3700);
  CHECK_EQ(load_status(prod_root, "email").failures_in_row, 0);
  CHECK(check_staleness(prod_root, w, t + 3720, StaleSettings()).problems.count("email") == 0);
  // the job disabled: not watched
  CHECK(atomic_write(jobs, R"({"jobs":[{"name":"news_source_email","enabled":false}]})"));
  w = watched_sources(jobs, none, prod_root);
  CHECK(std::find(w.begin(), w.end(), "email") == w.end());
}

// A251: finnhub's copy of a Benzinga story carried a time 4 hours early (12/19: 12 e-mail alerts, 12/22: 19); the
// earliest-time merge then aged the alert by 4 hours. A re-lister's time (finnhub, google, nasdaq) never moves a
// first-hand time, and a first-hand time replaces a re-lister's; two first-hand times keep the old OSA's earliest.
TEST(a251_relister_time_never_moves_a_first_hand_time) {
  Ts t = fri(9, 30);
  auto mail = item("email", "Acme wins a big contract", t, {"ACME"});
  auto fh = item("finnhub", "Acme wins a big contract", t - 4 * 3600, {"ACME"});
  Item m = *mail;
  CHECK(merge(m, *fh));             // the symbols / apis join ...
  CHECK_EQ(m.time, t);              // ... the time stays the alert's
  Item f = *fh;
  merge(f, *mail);                  // finnhub first, then the alert: the alert's time
  CHECK_EQ(f.time, t);
  auto wire = item("wires", "Acme wins a big contract", t - 60, {"ACME"});
  Item w = *mail;
  merge(w, *wire);                  // two first-hand sources: the earlier, as the old OSA
  CHECK_EQ(w.time, t - 60);
  auto g = item("google", "Acme wins a big contract", t - 5 * 3600, {"ACME"});
  Item two = *fh;
  merge(two, *g);                   // two re-listers: the earlier, as the old OSA
  CHECK_EQ(two.time, t - 5 * 3600);
  CHECK(!first_hand_api("finnhub"));
  CHECK(first_hand_api("benzinga"));
}

TEST_MAIN()
