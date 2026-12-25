// SPDX-License-Identifier: GPL-3.0-or-later
// The market data service against the old OSA's own files (the parity gate, docs/market_data.md). Recorded inputs are
// the old OSA's recorded provider answers or its 1 minute bar cache (raw provider records); the expected files are what
// the old OSA wrote (its feed's last line per bar, its reader's answers turned into bars_latest.json, its quote poller's
// day file on the same recorded tables). Every difference is counted and explained here.
#include <algorithm>
#include <fstream>
#include <map>
#include <set>
#include <sstream>

#include "json_io.h"
#include "market_feed.h"
#include "market_fetch.h"
#include "market_history.h"
#include "market_quotes.h"
#include "market_sip_cache.h"
#include "market_store.h"
#include "sources/sources.h"
#include "test_main.h"

using namespace osa;
using namespace osa::market;

namespace {
const std::string FX = std::string(OSA_BUILD_REPO) + "/osa_prod/cpp/tests/fixtures/";

std::string slurp(const std::string &p) {
  std::string s;
  read_text(p, s);
  return s;
}
std::vector<std::string> lines_of(const std::string &text) {
  std::vector<std::string> out;
  std::stringstream ss(text);
  std::string l;
  while(std::getline(ss, l))
    if(!l.empty()) out.push_back(l);
  return out;
}
std::string param(const news::Request &r, const std::string &k) {
  for(auto &p : r.params)
    if(p.first == k) return p.second;
  return "";
}

// Answers bars requests from recorded provider records: per timeframe, symbol -> records; start <= t (< end)
class BarsFixture : public news::Fetcher {
public:
  std::map<std::string, std::map<std::string, std::vector<OJ>>> recs;   // timeframe -> symbol -> records
  std::vector<news::Request> asked;
  news::Response get(const news::Request &r) override {
    asked.push_back(r);
    OJ doc = OJ::object();
    OJ bars = OJ::object();
    std::string tf = param(r, "timeframe"), start = param(r, "start"), end = param(r, "end");
    std::stringstream ss(param(r, "symbols"));
    std::string s;
    while(std::getline(ss, s, ',')) {
      auto &m = recs[tf];
      if(!m.count(s)) continue;
      OJ a = OJ::array();
      for(auto &x : m[s]) {
        std::string t = x["t"].get<std::string>();
        if(t >= start && (end.empty() || t <= end)) a.push_back(x);
      }
      if(!a.empty()) bars[s] = a;
    }
    doc["bars"] = bars;
    doc["next_page_token"] = nullptr;
    return news::Response{200, doc.dump(), ""};
  }
};

std::map<long long, std::string> by_ts(const std::vector<std::string> &lines) {
  std::map<long long, std::string> m;
  for(auto &l : lines) m[J::parse(l)["ts"].get<long long>()] = l;
  return m;
}
}  // namespace

// The earlier day's 5 minute lines (12/11) from the provider's 1 minute records: byte for byte the old OSA's last line of
// each bar in market/feed/2026-12-14/bars.jsonl (written from the provider's own 5 minute bars)
TEST(feed_prior_day_minutes_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// Today (12/14) end to end: one poll after the session over the old OSA's 1 minute cache as the provider's answer.
// The cache file is rewritten byte for byte; the 5 minute lines equal the old OSA's feed lines wherever the input has the
// whole bucket. MU: the old OSA's trader stopped refreshing MU's cache at 15:25 ET, so the input lacks 31 buckets and
// has one bucket partly (15:25: 2,271 of 9,069 shares): those 32 are explained by the input, not by osa_prod.
TEST(feed_today_poll_end_to_end) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A436: a poll whose bars could not be written (here the day file cannot be opened) says so and writes them all at the
// next poll. Before, they counted as written and were lost without a word
TEST(a436_bars_that_could_not_be_written_come_again) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A131: the feed service runs across midnight in one process. The new day's file must be whole on its own (readers
// read only the newest day file): every symbol's daily history and the earlier days' 5 minute bars again, though
// the same bars were written into yesterday's file by the same Feed object
TEST(feed_day_rollover_writes_a_whole_new_day_file) {
  std::string out = osa_test::scratch("market_feed_rollover"), in = out + "/in";
  atomic_write(in + "/screeners/sip/reports/sip_candidates.csv", "Ticker,Score\nAAA,1\nBBB,2\n");
  BarsFixture f;
  cal::Date d17{2026, 12, 17}, d18{2026, 12, 18};
  long n17 = cal::days_from_civil(d17);
  std::set<std::string> daily_dates;   // the sessions before 12/18
  for(long d = n17 - 60; d <= n17; d++) {
    cal::Date cd = cal::civil_from_days(d);
    if(!cal::is_trading_day(cd)) continue;
    daily_dates.insert(cal::iso(cd));
    for(std::string s : {"AAA", "BBB"}) {
      OJ r = OJ::object();
      r["t"] = cal::iso(cd) + "T05:00:00Z";
      r["o"] = 10.0;
      r["h"] = 11.0;
      r["l"] = 9.0;
      r["c"] = 10.5;
      r["v"] = 1000;
      f.recs["1Day"][s].push_back(r);
    }
    if(d >= n17 - 3 && d < n17)   // two 5 minute bars of the regular session on the days before 12/17
      for(int m : {10 * 60, 10 * 60 + 5}) {
        OJ r = OJ::object();
        r["t"] = cal::iso(cd) + "T" + (m == 600 ? std::string("15:00") : std::string("15:05")) + ":00Z";
        r["o"] = 10.0;
        r["h"] = 10.2;
        r["l"] = 9.9;
        r["c"] = 10.1;
        r["v"] = 500;
        f.recs["5Min"]["AAA"].push_back(r);
      }
  }
  FeedConfig cfg;
  cfg.index_symbols = {};
  cfg.sip_cache = false;
  Feed feed(out + "/stage", in, cfg);
  auto day_file = [&](const std::string &day, std::set<std::string> &dd, int &minutes) {
    dd.clear();
    minutes = 0;
    for(auto &l : lines_of(slurp(out + "/stage/market/feed/" + day + "/bars.jsonl"))) {
      J x = J::parse(l);
      if(x["k"] == "d" && x["s"] == "AAA") dd.insert(x["d"].get<std::string>());
      if(x["k"] == "m" && x["s"] == "AAA") minutes++;
    }
  };
  // 12/17 evening, then 12/18 00:05 and 09:00: the same object
  CHECK_EQ(feed.poll(f, cal::from_et(d17, 20 * 60 + 5)).failed, 0);
  std::set<std::string> dd;
  int m17 = 0, m18 = 0;
  day_file("2026-12-17", dd, m17);
  CHECK_EQ(dd.size(), daily_dates.size());
  CHECK(m17 > 0);
  FeedReport r = feed.poll(f, cal::from_et(d18, 5));
  CHECK_EQ(r.failed, 0);
  CHECK_EQ(r.backfill, 2 * static_cast<int>(daily_dates.size()));   // both symbols' history again
  day_file("2026-12-18", dd, m18);
  CHECK_EQ(dd.size(), daily_dates.size());   // the bug: only the bars that changed (none), so 0
  CHECK_EQ(m18, m17);                        // the earlier days' 5 minute bars again
  // a later poll the same day writes nothing again; a restart reads the day file back and writes nothing either
  size_t n = lines_of(slurp(out + "/stage/market/feed/2026-12-18/bars.jsonl")).size();
  feed.poll(f, cal::from_et(d18, 9 * 60));
  Feed again(out + "/stage", in, cfg);
  again.poll(f, cal::from_et(d18, 9 * 60 + 1));
  CHECK_EQ(lines_of(slurp(out + "/stage/market/feed/2026-12-18/bars.jsonl")).size(), n);
}

// Medium (c), late bars after a restart: a feed started mid-session (a new process, so the day's first poll: the
// earlier days' 5 minute bars, the recent daily bars) asks for today's 1 minute bars before anything else, so the
// cores' current bars are not held back by the catch-up; the catch-up still runs in the same poll
TEST(feed_restart_asks_for_todays_minutes_first) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// D45 / D51: the hold books' symbols join the one 5 minute feed (the hold step's hold_symbols.json; here MU is held,
// not a candidate): MU's 5 minute lines are written like a listed symbol's, and the mtf / htf caches are written for
// the SIP candidates only (YSXT) unless sip_cache_symbols is "listed"
TEST(feed_adds_hold_symbols_caches_for_candidates) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A123: a day core's held / working symbol (the SIP manager's day_symbols.json; MU is held, not on any list) joins
// the feed the same way: its 1 minute bars are fetched and its 5 minute lines written, so its stop and target are
// evaluated after it left the SIP lists (the old OSA's fast pass refreshed every held / working ticker)
TEST(feed_adds_day_core_symbols) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// A210: the ai group manager's day_symbols_ai.json (osa manager --group ai) joins the feed as day_symbols.json does
TEST(feed_adds_the_ai_group_managers_symbols) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// Daily lines from the provider's recorded 1Day answer (the old OSA's reader fixture, 11/20): the old OSA's feed file of
// 11/20 holds SPY's last lines for 11/16-11/20. 11/16-11/19 are byte-equal; 11/20 is the day in progress, recorded
// mid-day (18,344,755 shares) while the old OSA's last line is from the evening (151,876,908): a timing difference.
TEST(feed_daily_lines_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// bars_latest.json from the recorded answers: byte for byte the old OSA's reader answers (hold_history 1d and 60m,
// replayed with the same recorded bodies) in the hold run's bars_latest.json form
TEST(hold_history_bars_latest_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The quote day file: byte for byte what the old OSA's poller wrote from the same recorded tables (two polls: the band
// table misses one pick, so the broad table answers; the second poll appends without the header)
TEST(quotes_day_file_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// The whole-market table (var/osa_market_reader/finviz_info.csv) is the export's body as it came, taken only with
// its header first
TEST(info_table_body_kept_as_is) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}



// The trader's caches (an OTT contract): mtf and htf files from the provider's records, byte for byte the old OSA's
// var/osa_sip/cache/{mtf,htf}/2026-12-14 files (NEN, UTSI); the requests ask the old OSA's windows and adjustments
TEST(sip_cache_mtf_htf_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

// osa_market's read options (an OTT contract) from the feed files: the old OSA's osa_market (--rebuild of the same five
// feed files into its bar store, then the same reads) gave the expected files. The bar lines are byte for byte; the
// head line has the same keys (its heartbeat, records and pid are the writer's, not comparable)
namespace {
int run_osa_market(std::vector<std::string> args, std::string &out, std::string &err) {
  std::vector<char *> argv;
  args.insert(args.begin(), "osa_market");
  for(auto &a : args) argv.push_back(a.data());
  std::ostringstream o, e;
  int rc = osa_market_main(static_cast<int>(argv.size()), argv.data(), o, e);
  out = o.str();
  err = e.str();
  return rc;
}
std::string body_lines(const std::string &text) { return text.substr(text.find('\n') + 1); }
std::vector<std::string> head_keys(const std::string &text) {
  std::vector<std::string> k;
  J head = J::parse(text.substr(0, text.find('\n')), nullptr, false);
  if(head.is_object())
    for(auto it = head.begin(); it != head.end(); ++it) k.push_back(it.key());
  return k;
}
}  // namespace

TEST(osa_market_export_dump_byte_equal) {   // not in the public tree: it reads a real-data fixture, which this tree does not ship (see cpp/tests/README.md)
}

TEST_MAIN()
