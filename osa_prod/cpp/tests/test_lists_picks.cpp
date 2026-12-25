// SPDX-License-Identifier: GPL-3.0-or-later
// test_lists_picks: the hot picks (docs/lists.md "Hot picks"). The parity gate is the old OSA's own picks folder of
// 2026-12-14 (fixtures/picks_2026-12-14: requests.jsonl, 1,892 lines, and the active.json it folded at 20:01:56):
// osa_prod's fold of the same requests at the same time is byte-equal.
// The feeds (A196, A197): fixtures/picks_2026-12-18, the old OSA's own files of that trading day (its last full day before
// the takeover): requests.jsonl (every request from 12/17 20:00 to the end of 12/18), finviz_check_gainers.jsonl (the
// gainer rows of screeners/sip/validation/finviz_check/20261218.jsonl: each SIP run's top 20 Finviz gainers with rank,
// change, price, volume and the tradable verdict without the change floor, from the same export its feed ranked),
// feed_runs.json (each run's feed time and its "feed ..." words, from that run's log line [osa_sip.finviz_picks]:
// the feed read the picks folder then, after the run, and stamped its lines with the run's start).
#include <filesystem>
#include <map>
#include <set>

#include "calendar.h"
#include "json_io.h"
#include "picks.h"
#include "picks_feed.h"
#include "test_main.h"

using namespace osa;
using namespace osa::lists;
namespace P = osa::lists::picks;
namespace fs = std::filesystem;

namespace {

const std::string FIX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/picks_2026-12-14";

std::string slurp(const std::string &p) {
  std::string t;
  read_text(p, t);
  return t;
}

P::Naive at(const char *iso) { return *P::parse_naive(iso); }

P::RequestArgs add(const std::string &t, const std::string &source, const char *suffix) {
  P::RequestArgs a;
  a.ticker = t;
  a.source = source;
  a.id_suffix = suffix;
  return a;
}

}  // namespace

TEST(picks_fold_parity_2026_12_14) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(picks_request_line_as_old_osa_writes_it) {
  P::RequestArgs a = add(" aapl", "manual:tester", "abc123");
  a.reason = "  hot \t news  ";
  OJ r = P::make_request(a, at("2026-12-14T21:00:00"));
  CHECK_EQ(P::request_line(r),
           std::string("{\"id\": \"20261214210000-AAPL-abc123\", \"ticker\": \"AAPL\", \"side\": \"long\", \"reason\": \"hot news\", "
                       "\"source\": \"manual:tester\", \"created\": \"2026-12-14T21:00:00\", \"expires\": \"day\", "
                       "\"expires_at\": \"2026-12-15T20:00:00\", \"size_factor\": 1.0, \"sessions\": [\"pre\", \"regular\", \"post\"], "
                       "\"priority\": 5, \"action\": \"add\"}\n"));
  P::RequestArgs f = add("PLAY", "finviz:afterhours_gainers", "000001");
  f.expires = "post";
  f.sessions = "post";
  f.size_factor = 0.55556;   // round(x, 4) of the double (0.55555 is 0.5555 in Python too)
  OJ g = P::make_request(f, at("2026-12-14T20:00:01"));
  CHECK_EQ(g["priority"].get<long long>(), (long long)P::FEED_PRIORITY);
  CHECK_EQ(g["expires_at"].get<std::string>(), std::string("2026-12-15T20:00:00"));
  CHECK_EQ(g["sessions"].dump(), std::string("[\"post\"]"));
  CHECK_EQ(g["size_factor"].get<double>(), 0.5556);
}

TEST(picks_bad_requests_are_refused) {
  P::Naive now = at("2026-12-14T21:00:00");
  auto refused = [&](P::RequestArgs a) {
    try {
      P::make_request(a, now);
    } catch(const P::PickError &) {
      return true;
    }
    return false;
  };
  P::RequestArgs a = add("A;B", "manual:t", "x");
  CHECK(refused(a));
  a = add("TOOLONGTICKER", "manual:t", "x");
  CHECK(refused(a));
  a = add("AAPL", "web:t", "x");
  CHECK(refused(a));
  a = add("AAPL", "manual:t", "x");
  a.size_factor = 3.5;
  CHECK(refused(a));
  a.size_factor = 1;
  a.priority = 10;
  CHECK(refused(a));
  a.priority.reset();
  a.sessions = "pre,night";
  CHECK(refused(a));
  a.sessions = "";
  a.expires = "2026-12-14T20:00";
  CHECK(refused(a));
  a.expires = "tomorrow";
  CHECK(refused(a));
  a.expires = "day";
  a.side = "sideways";
  CHECK(refused(a));
  a.side = "SHORT";
  CHECK(!refused(a));
}

TEST(picks_a_manual_remove_keeps_the_feeds_out_until_it_expires) {
  std::vector<OJ> reqs;
  reqs.push_back(P::make_request(add("XYZ", "finviz:gainers", "000001"), at("2026-12-14T08:00:00")));
  P::RequestArgs rm;
  rm.ticker = "XYZ";
  rm.action = "remove";
  rm.source = "manual:tester";
  rm.expires = "regular";
  rm.id_suffix = "000002";
  reqs.push_back(P::make_request(rm, at("2026-12-14T09:00:00")));
  reqs.push_back(P::make_request(add("XYZ", "finviz:gainers", "000003"), at("2026-12-14T10:00:00")));   // kept out
  P::Fold f = P::fold_state(reqs, at("2026-12-14T10:30:00"));
  CHECK_EQ(f.picks.size(), (size_t)0);
  CHECK_EQ(f.blocked.dump(), std::string("{\"XYZ\":\"2026-12-14T16:00:00\"}"));
  // after the block, a feed comes back; a manual pick always gets in and wins over the feed
  reqs.push_back(P::make_request(add("XYZ", "finviz:gainers", "000004"), at("2026-12-14T16:05:00")));
  reqs.push_back(P::make_request(add("XYZ", "manual:tester", "000005"), at("2026-12-14T16:01:00")));
  f = P::fold_state(reqs, at("2026-12-14T16:10:00"));
  CHECK_EQ(f.picks.size(), (size_t)1);
  CHECK_EQ(f.picks[0]["id"].get<std::string>(), std::string("20261214160100-XYZ-000005"));
  CHECK(f.blocked.empty());
  // a feed's own remove takes only its own pick
  P::RequestArgs frm = rm;
  frm.source = "finviz:gainers";
  frm.id_suffix = "000006";
  reqs.push_back(P::make_request(frm, at("2026-12-14T16:20:00")));
  f = P::fold_state(reqs, at("2026-12-14T16:25:00"));
  CHECK_EQ(f.picks.size(), (size_t)1);
  // order: manual first, then priority, the oldest, the ticker
  std::vector<OJ> two = {P::make_request(add("BBB", "finviz:gainers", "1"), at("2026-12-14T08:00:00")),
                         P::make_request(add("AAA", "manual:t", "2"), at("2026-12-14T09:00:00"))};
  f = P::fold_state(two, at("2026-12-14T10:00:00"));
  CHECK_EQ(f.picks[0]["ticker"].get<std::string>(), std::string("AAA"));
}

TEST(picks_times_and_session_ends) {
  CHECK_EQ(P::iso(at("2026-12-14T20:00:00-05:00")), std::string("2026-12-14T20:00:00"));
  CHECK_EQ(P::iso(at("2026-12-15T01:00:00Z")), std::string("2026-12-14T20:00:00"));
  CHECK_EQ(P::iso(at("2026-12-14T09:30")), std::string("2026-12-14T09:30:00"));
  CHECK_EQ(P::iso(at("2026-12-14T09:30:05.250")), std::string("2026-12-14T09:30:05"));
  CHECK(!P::parse_naive("2026-12-14X09:30"));
  CHECK(!P::parse_naive("soon"));
  // Friday after the post session -> Monday; a holiday (Fri 12/25) is skipped: the calendar's trading days
  CHECK_EQ(P::iso(P::session_end(at("2026-12-11T21:00:00"), "day")), std::string("2026-12-14T20:00:00"));
  CHECK_EQ(P::iso(P::session_end(at("2026-12-24T21:00:00"), "pre")), std::string("2026-12-28T09:30:00"));
  if(cal::is_early_close(cal::Date{2026, 11, 27}))
    CHECK_EQ(P::iso(P::session_end(at("2026-11-27T10:00:00"), "regular")), std::string("2026-11-27T13:00:00"));
}

TEST(picks_folder_append_and_expire) {
  std::string dir = osa_test::scratch("lists_picks") + "/picks";
  P::RequestArgs a = add("AAPL", "manual:tester", "abc123");
  a.expires = "2026-12-14T21:30";
  OJ doc = P::append(dir, {P::make_request(a, at("2026-12-14T21:00:00"))}, at("2026-12-14T21:00:00"));
  CHECK_EQ(doc["counts"]["active"].get<long long>(), 1LL);
  CHECK(fs::exists(P::active_path(dir)));
  doc = P::write_active(dir, at("2026-12-14T21:31:00"));
  CHECK_EQ(doc["counts"]["active"].get<long long>(), 0LL);
  CHECK_EQ(doc["counts"]["requests"].get<long long>(), 1LL);
  std::vector<std::string> warns;
  atomic_write(P::requests_path(dir), slurp(P::requests_path(dir)) + "not json\n{\"action\": \"add\"}\n");
  CHECK_EQ(P::read_requests(dir, &warns).size(), (size_t)1);
  CHECK_EQ(warns.size(), (size_t)2);
}

namespace {
const std::string FIX18 = std::string(OSA_BUILD_REPO) + "/cpp/tests/fixtures/picks_2026-12-18";

std::string s_of(const OJ &p, const char *k) {
  auto it = p.find(k);
  return it != p.end() && it->is_string() ? it->get<std::string>() : "";
}
// a request line with the id's random part (its last 6 characters) blanked
std::string no_suffix(OJ r) {
  std::string id = s_of(r, "id");
  if(id.size() > 6) r["id"] = id.substr(0, id.size() - 6) + "xxxxxx";
  return P::request_line(r);
}
std::vector<OJ> lines_of(const std::string &path) {
  std::vector<OJ> out;
  std::istringstream in(slurp(path));
  std::string l;
  while(std::getline(in, l))
    if(!l.empty()) out.push_back(OJ::parse(l));
  return out;
}
}  // namespace

// The feed's request lines as the old OSA wrote them: replay 12/18 run by run. Before each run's feed the day's other
// requests (manual, news, triggers) written up to its feed time go into a fresh picks folder, then osa_prod's feed runs on that run's ranked
// gainers with the old OSA's tradable verdicts. A run whose 5 picks all lie in the recorded top 20 is fully known: its
// lines must equal the old OSA's (the id's random part aside). A run that needed rank 21 or lower (not recorded) takes
// the old OSA's own lines, so the next runs start from the same folder.
TEST(picks_finviz_feed_parity_2026_12_18) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST(picks_finviz_feed_rules) {
  std::string dir = osa_test::scratch("picks_feed_rules") + "/picks";
  auto g = [](const char *t, double change, double price, double volume) {
    P::Gainer x;
    x.ticker = t;
    x.change = change;
    x.price = price;
    x.volume = volume;
    return x;
  };
  // ranked by change, the first of a repeated ticker, only gainers
  auto ranked = P::rank_gainers({g("bbb ", 0.30, 5, 1e6), g("AAA", 0.50, 5, 1e6), g("BBB", 0.90, 5, 1e6), g("DN", -0.1, 5, 1e6)});
  CHECK_EQ(ranked.size(), (size_t)2);
  CHECK_EQ(ranked[0].ticker, std::string("AAA"));
  CHECK_EQ(ranked[1].rank, 2LL);
  P::FeedRules rules;
  rules.max = 2;
  rules.why_not = [](const P::Gainer &x) { return x.ticker == "ETFX" ? std::string("ETF not on the fast 3x list") : std::string(); };
  // a manual pick and a manual remove are skipped and do not count; the change floor; the top 2 become picks
  P::RequestArgs m = add("MAN", "manual:tester", "000001");
  P::RequestArgs rm;
  rm.ticker = "BLK";
  rm.action = "remove";
  rm.source = "manual:tester";
  rm.id_suffix = "000002";
  P::append(dir, {P::make_request(m, at("2026-12-14T10:00:00")), P::make_request(rm, at("2026-12-14T10:00:00"))}, at("2026-12-14T10:00:00"));
  auto top = P::rank_gainers({g("MAN", 0.9, 3, 2e6), g("BLK", 0.8, 3, 2e6), g("ETFX", 0.7, 3, 2e6), g("ONE", 0.6, 3, 2e6), g("TWO", 0.5, 3, 2e6),
                              g("LOW", 0.05, 3, 2e6)});
  OJ o = P::feed(dir, top, "regular", rules, at("2026-12-14T10:05:00"), "000003");
  CHECK_EQ(o["written"].dump(), std::string("[\"ONE\",\"TWO\"]"));
  CHECK_EQ(o["skipped"]["MAN"].get<std::string>(), std::string("already a hot pick (manual:tester)"));
  CHECK_EQ(o["skipped"]["BLK"].get<std::string>(), std::string("removed by hand"));
  CHECK_EQ(o["skipped"]["ETFX"].get<std::string>(), std::string("ETF not on the fast 3x list"));
  auto reqs = P::read_requests(dir, nullptr);
  CHECK_EQ(P::request_line(reqs[2]),
           std::string("{\"id\": \"20261214100500-ONE-000003\", \"ticker\": \"ONE\", \"side\": \"long\", \"reason\": \"Finviz gainers #4: +60.0%, "
                       "volume 2,000,000, $3.00\", \"source\": \"finviz:gainers\", \"created\": \"2026-12-14T10:05:00\", \"expires\": \"regular\", "
                       "\"expires_at\": \"2026-12-14T16:00:00\", \"size_factor\": 1.0, \"sessions\": [\"regular\"], \"priority\": 1, \"action\": \"add\"}\n"));
  // the next run (top 3): ONE kept, TWO left the top (removed: the feed's own pick only), LOW under the 10 % floor
  rules.max = 3;
  top = P::rank_gainers({g("ONE", 0.6, 3, 2e6), g("NEW", 0.4, 3, 2e6), g("LOW", 0.05, 3, 2e6)});
  o = P::feed(dir, top, "regular", rules, at("2026-12-14T10:10:00"), "000004");
  CHECK_EQ(o["kept"].dump(), std::string("[\"ONE\"]"));
  CHECK_EQ(o["written"].dump(), std::string("[\"NEW\"]"));
  CHECK_EQ(o["removed"].dump(), std::string("[\"TWO\"]"));
  CHECK_EQ(o["skipped"]["LOW"].get<std::string>(), std::string("change +5.0% under 10%"));
  reqs = P::read_requests(dir, nullptr);
  CHECK_EQ(P::request_line(reqs.back()),
           std::string("{\"id\": \"20261214101000-TWO-000004\", \"ticker\": \"TWO\", \"side\": \"long\", \"reason\": \"left the Finviz top 3\", "
                       "\"source\": \"finviz:gainers\", \"created\": \"2026-12-14T10:10:00\", \"expires\": \"regular\", \"expires_at\": "
                       "\"2026-12-14T16:00:00\", \"size_factor\": 1.0, \"sessions\": [\"pre\", \"regular\", \"post\"], \"priority\": 1, \"action\": "
                       "\"remove\"}\n"));
  P::Fold f = P::fold_state(reqs, at("2026-12-14T10:11:00"));
  std::set<std::string> active;
  for(auto &p : f.picks) active.insert(s_of(p, "ticker"));
  CHECK((active == std::set<std::string>{"MAN", "ONE", "NEW"}));
  // the screens per session; the switch files (off wins; default off, as the old OSA)
  CHECK_EQ(P::feed_screen("pre"), std::string("premarket_gainers"));
  CHECK_EQ(P::feed_screen("post"), std::string("afterhours_gainers"));
  std::string run = osa_test::scratch("picks_feed_switch");
  CHECK(!P::feed_switch(run).first);
  atomic_write(run + "/finviz_picks.on", "");
  CHECK(P::feed_switch(run).first);
  atomic_write(run + "/finviz_picks.off", "");
  CHECK_EQ(P::feed_switch(run).second, std::string("finviz_picks.off"));
}

// the news hot path's pick line (A197): the old OSA's `osa_sip_picks add SYM --reason R --expires day --user news_hot
// --priority 3`, byte for byte against its own line of 12/18
TEST(picks_hot_pick_line_as_old_osa_wrote_it) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
